"""
Copy trade listener that monitors target wallet transactions.

Monitors specified wallet addresses for buy/sell activity on pump.fun
and letsbonk.fun platforms via WebSocket logsSubscribe.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable

import websockets
from solders.pubkey import Pubkey

from interfaces.core import Platform, TokenInfo
from monitoring.base_listener import BaseTokenListener
from monitoring.copy_trade_parser import CopyTradeParser, TransactionType
from utils.logger import get_logger

logger = get_logger(__name__)


class CopyTradeListener(BaseTokenListener):
    """Listener for copy trading that monitors target wallet transactions."""

    def __init__(
        self,
        wss_endpoint: str,
        target_wallets: list[str],
        platforms: list[Platform] | None = None,
    ):
        """Initialize copy trade listener.

        Args:
            wss_endpoint: WebSocket endpoint URL
            target_wallets: List of wallet addresses to monitor
            platforms: List of platforms to monitor (if None, monitor all)
        """
        super().__init__()
        self.wss_endpoint = wss_endpoint
        self.ping_interval = 20  # seconds

        # Convert wallet strings to Pubkey objects
        self.target_wallets = []
        for wallet in target_wallets:
            try:
                pubkey = Pubkey.from_string(wallet)
                self.target_wallets.append(pubkey)
                logger.info(f"Monitoring target wallet: {wallet}")
            except Exception as e:
                logger.error(f"Invalid wallet address '{wallet}': {e}")

        if not self.target_wallets:
            raise ValueError("No valid target wallets provided for copy trading")

        # Set up platforms to monitor
        if platforms is None:
            self.platforms = [Platform.PUMP_FUN, Platform.LETS_BONK]
        else:
            self.platforms = platforms

        # Initialize parser with IDL parsers for supported platforms
        self._init_parser()

        logger.info(
            f"Copy trade listener initialized for {len(self.target_wallets)} wallet(s) "
            f"on platforms: {[p.value for p in self.platforms]}"
        )

    def _init_parser(self) -> None:
        """Initialize the copy trade parser with platform IDL parsers."""
        pumpfun_parser = None
        letsbonk_parser = None

        # Load IDL parsers for platforms we're monitoring
        if Platform.PUMP_FUN in self.platforms:
            try:
                from utils.idl_parser import IDLParser

                pumpfun_parser = IDLParser.from_json("idl/pump_fun_idl.json")
                logger.debug("Loaded pump.fun IDL parser")
            except Exception as e:
                logger.warning(f"Could not load pump.fun IDL parser: {e}")

        if Platform.LETS_BONK in self.platforms:
            try:
                from utils.idl_parser import IDLParser

                letsbonk_parser = IDLParser.from_json("idl/pump_swap_idl.json")
                logger.debug("Loaded letsbonk IDL parser")
            except Exception as e:
                logger.warning(f"Could not load letsbonk IDL parser: {e}")

        self.parser = CopyTradeParser(
            pumpfun_idl_parser=pumpfun_parser,
            letsbonk_idl_parser=letsbonk_parser,
        )

    async def listen_for_tokens(
        self,
        token_callback: Callable[[TokenInfo], Awaitable[None]],
        match_string: str | None = None,
        creator_address: str | None = None,
    ) -> None:
        """Listen for buy/sell transactions from target wallets.

        Note: This listener uses a different callback pattern than token creation listeners.
        The token_callback will be called with synthetic TokenInfo objects that represent
        copy trade actions (buy/sell signals).

        Args:
            token_callback: Callback function for detected trades
            match_string: Optional string to match in token name/symbol (not used for copy trading)
            creator_address: Optional creator address filter (not used for copy trading)
        """
        # Store callback for use in transaction handler
        self._token_callback = token_callback
        self._match_string = match_string
        self._creator_address = creator_address

        while True:
            try:
                async with websockets.connect(self.wss_endpoint) as websocket:
                    # Subscribe to logs for all target wallets
                    await self._subscribe_to_wallets(websocket)

                    # Start ping task to keep connection alive
                    ping_task = asyncio.create_task(self._ping_loop(websocket))

                    try:
                        await self._process_messages(websocket)
                    finally:
                        ping_task.cancel()
                        try:
                            await ping_task
                        except asyncio.CancelledError:
                            pass

            except websockets.exceptions.ConnectionClosed:
                logger.warning(
                    "WebSocket connection closed. Reconnecting in 5 seconds..."
                )
                await asyncio.sleep(5)
            except Exception:
                logger.exception(
                    "Error in copy trade listener. Reconnecting in 5 seconds..."
                )
                await asyncio.sleep(5)

    async def _subscribe_to_wallets(self, websocket) -> None:
        """Subscribe to transaction logs for target wallets.

        Args:
            websocket: WebSocket connection
        """
        # Subscribe to logs mentioning any of our target wallets
        # We use logsSubscribe with mention filter for each wallet
        for wallet in self.target_wallets:
            subscription_request = {
                "jsonrpc": "2.0",
                "id": f"copy_trade_{wallet}",
                "method": "logsSubscribe",
                "params": [
                    {"mentions": [str(wallet)]},
                    {"commitment": "confirmed"},
                ],
            }

            await websocket.send(json.dumps(subscription_request))
            logger.debug(f"Subscribed to logs for wallet: {wallet}")

        # Wait for subscription confirmations
        for _ in range(len(self.target_wallets)):
            try:
                response = await asyncio.wait_for(websocket.recv(), timeout=10.0)
                response_data = json.loads(response)
                if "result" in response_data:
                    logger.info(
                        f"Subscription confirmed: {response_data.get('id', 'unknown')}"
                    )
                elif "error" in response_data:
                    logger.error(f"Subscription error: {response_data['error']}")
            except TimeoutError:
                logger.warning("Timeout waiting for subscription confirmation")

    async def _ping_loop(self, websocket) -> None:
        """Send periodic pings to keep connection alive.

        Args:
            websocket: WebSocket connection
        """
        while True:
            try:
                await asyncio.sleep(self.ping_interval)
                await websocket.ping()
            except Exception:
                logger.exception("Error sending ping")
                break

    async def _process_messages(self, websocket) -> None:
        """Process incoming WebSocket messages.

        Args:
            websocket: WebSocket connection
        """
        async for message in websocket:
            try:
                data = json.loads(message)

                # Skip subscription confirmations and pong messages
                if "method" not in data:
                    continue

                if data.get("method") == "logsNotification":
                    await self._handle_log_notification(data)

            except json.JSONDecodeError:
                logger.warning("Failed to decode WebSocket message")
            except Exception:
                logger.exception("Error processing WebSocket message")

    async def _handle_log_notification(self, data: dict) -> None:
        """Handle a log notification from the WebSocket.

        Args:
            data: Log notification data
        """
        try:
            params = data.get("params", {})
            result = params.get("result", {})
            value = result.get("value", {})

            signature = value.get("signature")
            logs = value.get("logs", [])

            if not signature or not logs:
                return

            # Determine which target wallet this transaction involves
            target_wallet = self._find_target_wallet_in_logs(logs)
            if not target_wallet:
                return

            # Parse the transaction
            parsed_tx = self.parser.parse_transaction_from_logs(
                logs, signature, target_wallet
            )

            if not parsed_tx:
                return

            # Log the detected transaction
            logger.info(
                f"Detected {parsed_tx.transaction_type.value} transaction from target wallet "
                f"{target_wallet}: {signature}"
            )

            # Handle based on transaction type
            if parsed_tx.transaction_type == TransactionType.BUY:
                await self._handle_buy_signal(parsed_tx, signature)
            elif parsed_tx.transaction_type == TransactionType.SELL:
                await self._handle_sell_signal(parsed_tx, signature)
            elif parsed_tx.transaction_type == TransactionType.TOKEN_MINT:
                logger.debug(f"Target wallet minted a new token: {signature}")

        except Exception:
            logger.exception("Error handling log notification")

    def _find_target_wallet_in_logs(self, logs: list[str]) -> Pubkey | None:
        """Find which target wallet is mentioned in the logs.

        Args:
            logs: Transaction logs

        Returns:
            Target wallet Pubkey if found, None otherwise
        """
        # Check which of our target wallets appears in the logs
        for wallet in self.target_wallets:
            wallet_str = str(wallet)
            if any(wallet_str in log for log in logs):
                return wallet

        return None

    async def _handle_buy_signal(self, parsed_tx, signature: str) -> None:
        """Handle a buy signal from target wallet.

        Note: This is a basic implementation that detects buy signals but does not
        yet fully integrate with the trading system. Full implementation requires:
        1. Fetching the complete transaction from RPC
        2. Extracting mint address and creating TokenInfo object
        3. Calling token_callback to trigger the buy

        Args:
            parsed_tx: Parsed transaction
            signature: Transaction signature
        """
        logger.info(
            f"Buy signal detected: {parsed_tx.sol_amount} lamports, "
            f"platform: {parsed_tx.platform.value if parsed_tx.platform else 'unknown'}"
        )
        logger.warning(
            "Copy trade buy signal detected but full transaction parsing is not yet implemented. "
            "This feature requires additional development to fetch and parse complete transaction data."
        )

    async def _handle_sell_signal(self, parsed_tx, signature: str) -> None:
        """Handle a sell signal from target wallet.

        Note: This is a basic implementation that detects sell signals but does not
        yet fully integrate with the trading system. Full implementation requires:
        1. Extracting which token was sold
        2. Checking if we hold that token
        3. Executing sell if copy_selling is enabled

        Args:
            parsed_tx: Parsed transaction
            signature: Transaction signature
        """
        logger.info(
            f"Sell signal detected: {parsed_tx.sol_amount} lamports, "
            f"platform: {parsed_tx.platform.value if parsed_tx.platform else 'unknown'}"
        )
        logger.warning(
            "Copy trade sell signal detected but sell execution is not yet implemented. "
            "This feature requires integration with position tracking and UniversalTrader."
        )

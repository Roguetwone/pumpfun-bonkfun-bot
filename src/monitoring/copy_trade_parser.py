"""
Copy trade transaction parser.

Parses transactions from target wallets to detect buy/sell activity
on pump.fun and letsbonk.fun platforms.
"""

import struct
from enum import Enum
from typing import Any

from solders.pubkey import Pubkey

from interfaces.core import Platform
from utils.idl_parser import IDLParser
from utils.logger import get_logger

logger = get_logger(__name__)


class TransactionType(Enum):
    """Types of transactions we detect in copy trading."""

    BUY = "buy"
    SELL = "sell"
    MIGRATION = "migration"
    TOKEN_MINT = "token_mint"
    UNKNOWN = "unknown"


class CopyTradeTransaction:
    """Represents a parsed copy trade transaction."""

    def __init__(
        self,
        transaction_type: TransactionType,
        mint: Pubkey | None = None,
        sol_amount: int | None = None,
        token_amount: int | None = None,
        platform: Platform | None = None,
        signature: str | None = None,
        bonding_curve: Pubkey | None = None,
        pool_state: Pubkey | None = None,
        additional_data: dict[str, Any] | None = None,
    ):
        """Initialize copy trade transaction.

        Args:
            transaction_type: Type of transaction (buy, sell, etc.)
            mint: Token mint address
            sol_amount: Amount of SOL involved (in lamports)
            token_amount: Amount of tokens involved
            platform: Platform where transaction occurred
            signature: Transaction signature
            bonding_curve: Bonding curve address (pump.fun)
            pool_state: Pool state address (letsbonk)
            additional_data: Any additional parsed data
        """
        self.transaction_type = transaction_type
        self.mint = mint
        self.sol_amount = sol_amount
        self.token_amount = token_amount
        self.platform = platform
        self.signature = signature
        self.bonding_curve = bonding_curve
        self.pool_state = pool_state
        self.additional_data = additional_data or {}

    def __repr__(self) -> str:
        """String representation of transaction."""
        return (
            f"CopyTradeTransaction(type={self.transaction_type.value}, "
            f"mint={self.mint}, sol={self.sol_amount}, "
            f"tokens={self.token_amount}, platform={self.platform})"
        )


class CopyTradeParser:
    """Parser for copy trade transactions."""

    def __init__(
        self,
        pumpfun_idl_parser: IDLParser | None = None,
        letsbonk_idl_parser: IDLParser | None = None,
    ):
        """Initialize copy trade parser with platform IDL parsers.

        Args:
            pumpfun_idl_parser: IDL parser for pump.fun
            letsbonk_idl_parser: IDL parser for letsbonk (pump_swap)
        """
        self._pumpfun_parser = pumpfun_idl_parser
        self._letsbonk_parser = letsbonk_idl_parser

        # Initialize discriminators for pump.fun if parser provided
        if self._pumpfun_parser:
            self._init_pumpfun_discriminators()

        # Initialize discriminators for letsbonk if parser provided
        if self._letsbonk_parser:
            self._init_letsbonk_discriminators()

        logger.info("Copy trade parser initialized")

    def _init_pumpfun_discriminators(self) -> None:
        """Initialize pump.fun instruction discriminators."""
        instruction_discriminators = (
            self._pumpfun_parser.get_instruction_discriminators()
        )

        # Buy instruction
        self._pumpfun_buy_discriminator = instruction_discriminators.get("buy")
        if self._pumpfun_buy_discriminator:
            self._pumpfun_buy_disc_int = struct.unpack(
                "<Q", self._pumpfun_buy_discriminator
            )[0]
            logger.debug(
                f"Pump.fun buy discriminator: {self._pumpfun_buy_discriminator.hex()}"
            )

        # Sell instruction
        self._pumpfun_sell_discriminator = instruction_discriminators.get("sell")
        if self._pumpfun_sell_discriminator:
            self._pumpfun_sell_disc_int = struct.unpack(
                "<Q", self._pumpfun_sell_discriminator
            )[0]
            logger.debug(
                f"Pump.fun sell discriminator: {self._pumpfun_sell_discriminator.hex()}"
            )

        # Create instructions
        self._pumpfun_create_discriminator = instruction_discriminators.get("create")
        self._pumpfun_create_v2_discriminator = instruction_discriminators.get(
            "create_v2"
        )

    def _init_letsbonk_discriminators(self) -> None:
        """Initialize letsbonk instruction discriminators."""
        instruction_discriminators = (
            self._letsbonk_parser.get_instruction_discriminators()
        )

        # Buy instruction (swap)
        self._letsbonk_buy_discriminator = instruction_discriminators.get("swap")
        if self._letsbonk_buy_discriminator:
            self._letsbonk_buy_disc_int = struct.unpack(
                "<Q", self._letsbonk_buy_discriminator
            )[0]
            logger.debug(
                f"LetsBonk swap discriminator: {self._letsbonk_buy_discriminator.hex()}"
            )

    def parse_transaction_from_logs(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a transaction from logs to detect buy/sell activity.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: The target wallet we're monitoring

        Returns:
            Parsed transaction if it's a buy/sell, None otherwise
        """
        # Check for pump.fun transactions
        if any(
            "Program 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P invoke" in log
            for log in logs
        ):
            return self._parse_pumpfun_transaction(logs, signature, target_wallet)

        # Check for letsbonk transactions
        if any(
            "Program PSwapYFWL2nZvug36PRoUkMb1FdWKepQ4njn9Vd6mqV invoke" in log
            for log in logs
        ):
            return self._parse_letsbonk_transaction(logs, signature, target_wallet)

        return None

    def _parse_pumpfun_transaction(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a pump.fun transaction.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: Target wallet being monitored

        Returns:
            Parsed transaction or None
        """
        # Detect instruction type
        is_buy = any("Program log: Instruction: Buy" in log for log in logs)
        is_sell = any("Program log: Instruction: Sell" in log for log in logs)
        is_create = any(
            "Program log: Instruction: Create" in log
            or "Program log: Instruction: Create_v2" in log
            for log in logs
        )

        if is_buy:
            return self._parse_pumpfun_buy(logs, signature, target_wallet)
        elif is_sell:
            return self._parse_pumpfun_sell(logs, signature, target_wallet)
        elif is_create:
            return CopyTradeTransaction(
                transaction_type=TransactionType.TOKEN_MINT,
                platform=Platform.PUMP_FUN,
                signature=signature,
            )

        return None

    def _parse_pumpfun_buy(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a pump.fun buy transaction.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: Target wallet

        Returns:
            Parsed buy transaction
        """
        # Look for transfer logs to extract amounts
        # In a buy: SOL goes in, tokens come out
        # Pattern: "Transfer: <from> -> <to>, lamports: <amount>"

        sol_amount = None
        token_amount = None
        mint = None

        # Parse logs for amounts
        for log in logs:
            if "Transfer:" in log and "lamports" in log:
                # Extract SOL transfer amount
                try:
                    parts = log.split("lamports:")
                    if len(parts) > 1:
                        sol_amount = int(parts[1].strip())
                except (ValueError, IndexError):
                    pass

        # Try to extract mint from program data
        # In pump.fun, the mint is typically in the instruction accounts
        # For now, we'll rely on event parsing in the listener

        return CopyTradeTransaction(
            transaction_type=TransactionType.BUY,
            sol_amount=sol_amount,
            token_amount=token_amount,
            platform=Platform.PUMP_FUN,
            signature=signature,
        )

    def _parse_pumpfun_sell(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a pump.fun sell transaction.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: Target wallet

        Returns:
            Parsed sell transaction
        """
        # In a sell: tokens go in, SOL comes out
        sol_amount = None
        token_amount = None

        for log in logs:
            if "Transfer:" in log and "lamports" in log:
                try:
                    parts = log.split("lamports:")
                    if len(parts) > 1:
                        sol_amount = int(parts[1].strip())
                except (ValueError, IndexError):
                    pass

        return CopyTradeTransaction(
            transaction_type=TransactionType.SELL,
            sol_amount=sol_amount,
            token_amount=token_amount,
            platform=Platform.PUMP_FUN,
            signature=signature,
        )

    def _parse_letsbonk_transaction(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a letsbonk transaction.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: Target wallet

        Returns:
            Parsed transaction or None
        """
        # Check for swap instruction
        is_swap = any("Program log: Instruction: Swap" in log for log in logs)

        if is_swap:
            # Determine if it's a buy or sell based on token flow
            # Buy: SOL -> Token
            # Sell: Token -> SOL
            return self._parse_letsbonk_swap(logs, signature, target_wallet)

        return None

    def _parse_letsbonk_swap(
        self, logs: list[str], signature: str, target_wallet: Pubkey
    ) -> CopyTradeTransaction | None:
        """Parse a letsbonk swap transaction.

        Args:
            logs: Transaction logs
            signature: Transaction signature
            target_wallet: Target wallet

        Returns:
            Parsed swap transaction
        """
        # Parse transfer logs to determine direction
        # For now, return a generic buy transaction
        # More sophisticated parsing can be added later

        return CopyTradeTransaction(
            transaction_type=TransactionType.BUY,
            platform=Platform.LETS_BONK,
            signature=signature,
        )

    def parse_transaction_from_instruction_data(
        self,
        instruction_data: bytes,
        accounts: list[Pubkey],
        platform: Platform,
        target_wallet: Pubkey,
    ) -> CopyTradeTransaction | None:
        """Parse transaction from instruction data.

        Args:
            instruction_data: Raw instruction data
            accounts: Account keys involved in instruction
            platform: Platform (pump.fun or letsbonk)
            target_wallet: Target wallet being monitored

        Returns:
            Parsed transaction or None
        """
        if len(instruction_data) < 8:
            logger.debug(
                f"Instruction data too short ({len(instruction_data)} bytes) to parse discriminator"
            )
            return None

        discriminator = struct.unpack("<Q", instruction_data[:8])[0]

        if platform == Platform.PUMP_FUN and self._pumpfun_parser:
            # Check for buy
            if (
                hasattr(self, "_pumpfun_buy_disc_int")
                and discriminator == self._pumpfun_buy_disc_int
            ):
                # Parse buy instruction data
                # Buy format: discriminator (8 bytes) + amount (8 bytes) + maxSolCost (8 bytes)
                if len(instruction_data) >= 24:
                    token_amount = struct.unpack("<Q", instruction_data[8:16])[0]
                    max_sol = struct.unpack("<Q", instruction_data[16:24])[0]

                    return CopyTradeTransaction(
                        transaction_type=TransactionType.BUY,
                        token_amount=token_amount,
                        sol_amount=max_sol,
                        platform=Platform.PUMP_FUN,
                    )

            # Check for sell
            if (
                hasattr(self, "_pumpfun_sell_disc_int")
                and discriminator == self._pumpfun_sell_disc_int
            ):
                # Parse sell instruction data
                # Sell format: discriminator (8 bytes) + amount (8 bytes) + minSolOutput (8 bytes)
                if len(instruction_data) >= 24:
                    token_amount = struct.unpack("<Q", instruction_data[8:16])[0]
                    min_sol = struct.unpack("<Q", instruction_data[16:24])[0]

                    return CopyTradeTransaction(
                        transaction_type=TransactionType.SELL,
                        token_amount=token_amount,
                        sol_amount=min_sol,
                        platform=Platform.PUMP_FUN,
                    )

        elif platform == Platform.LETS_BONK and self._letsbonk_parser:
            # Check for swap
            if (
                hasattr(self, "_letsbonk_buy_disc_int")
                and discriminator == self._letsbonk_buy_disc_int
            ):
                return CopyTradeTransaction(
                    transaction_type=TransactionType.BUY,
                    platform=Platform.LETS_BONK,
                )

        return None

"""
Progressive seller for selling positions in multiple chunks.

Implements a strategy that sells positions in configurable chunks
with delays between each chunk to reduce market impact.
"""

import asyncio
from typing import Any

from solders.pubkey import Pubkey

from interfaces.core import TokenInfo
from trading.base import TradeResult
from trading.platform_aware import PlatformAwareSeller
from utils.logger import get_logger

logger = get_logger(__name__)


class ProgressiveSeller:
    """Sells positions progressively in multiple chunks."""

    def __init__(
        self,
        seller: PlatformAwareSeller,
        chunks: list[float] | None = None,
        delay: int = 30,
    ):
        """Initialize progressive seller.

        Args:
            seller: Platform-aware seller to use for executing sells
            chunks: List of percentages for each chunk (must sum to 1.0)
                   Default: [0.4, 0.4, 0.2] (40%, 40%, 20%)
            delay: Delay in seconds between chunks
        """
        self.seller = seller
        self.chunks = chunks or [0.4, 0.4, 0.2]
        self.delay = delay

        # Validate chunks sum to 1.0
        total = sum(self.chunks)
        if abs(total - 1.0) > 0.001:  # Allow small floating point error
            raise ValueError(
                f"Chunks must sum to 1.0, got {total}. Chunks: {self.chunks}"
            )

        logger.info(
            f"Progressive seller initialized with chunks: {self.chunks}, "
            f"delay: {delay}s"
        )

    async def execute_progressive_sell(
        self,
        token_info: TokenInfo,
        total_token_amount: float,
        token_price: float | None = None,
    ) -> list[TradeResult]:
        """Execute a progressive sell in chunks.

        Args:
            token_info: Token information
            total_token_amount: Total amount of tokens to sell
            token_price: Optional token price (to avoid RPC delay)

        Returns:
            List of trade results, one for each chunk
        """
        results = []
        remaining_amount = total_token_amount

        logger.info(
            f"Starting progressive sell of {total_token_amount} {token_info.symbol} "
            f"in {len(self.chunks)} chunks"
        )

        for i, chunk_percentage in enumerate(self.chunks):
            chunk_num = i + 1
            is_last_chunk = chunk_num == len(self.chunks)

            # Calculate chunk amount
            if is_last_chunk:
                # Sell all remaining tokens in the last chunk to avoid dust
                chunk_amount = remaining_amount
            else:
                chunk_amount = total_token_amount * chunk_percentage

            logger.info(
                f"Chunk {chunk_num}/{len(self.chunks)}: "
                f"Selling {chunk_amount:.2f} tokens ({chunk_percentage * 100:.1f}%)"
            )

            # Execute sell for this chunk
            try:
                result = await self.seller.execute(
                    token_info,
                    token_amount=chunk_amount,
                    token_price=token_price,
                )

                results.append(result)

                if result.success:
                    logger.info(
                        f"Chunk {chunk_num} sold successfully: "
                        f"{result.amount} tokens for {result.price:.8f} SOL each"
                    )
                    remaining_amount -= chunk_amount

                    # Wait before next chunk (unless it's the last chunk)
                    if not is_last_chunk:
                        logger.info(
                            f"Waiting {self.delay}s before next chunk..."
                        )
                        await asyncio.sleep(self.delay)
                else:
                    logger.error(
                        f"Chunk {chunk_num} failed: {result.error_message}"
                    )
                    # Continue with remaining chunks even if one fails

            except Exception as e:
                logger.exception(f"Error selling chunk {chunk_num}: {e}")
                # Create a failed result
                failed_result = TradeResult(
                    success=False,
                    error_message=f"Exception during chunk {chunk_num}: {str(e)}",
                )
                results.append(failed_result)

        # Log summary
        successful_chunks = sum(1 for r in results if r.success)
        total_sold = sum(r.amount for r in results if r.success and r.amount)

        logger.info(
            f"Progressive sell completed: {successful_chunks}/{len(self.chunks)} "
            f"chunks successful, {total_sold:.2f} tokens sold"
        )

        return results

    def get_chunk_info(self) -> dict[str, Any]:
        """Get information about chunk configuration.

        Returns:
            Dictionary with chunk configuration info
        """
        return {
            "chunks": self.chunks,
            "delay_seconds": self.delay,
            "num_chunks": len(self.chunks),
            "chunk_percentages": [f"{c * 100:.1f}%" for c in self.chunks],
        }

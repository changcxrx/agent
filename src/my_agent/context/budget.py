"""工作窗口预算。默认预留窗口的 1/8 和 1/64，允许环境变量覆盖。"""
import os
from dataclasses import dataclass
from ..memory.short_term.store import SessionError


@dataclass(frozen=True)
class TokenBudget:
    window: int
    output: int
    margin: int

    @classmethod
    def configured(cls, size):
        try:
            output = int(os.getenv("OUTPUT_RESERVE_TOKENS", size // 8))
            margin = int(os.getenv("SAFETY_MARGIN_TOKENS", size // 64))
        except ValueError as exc:
            raise SessionError("输出预留和安全余量必须为整数") from exc
        if min(output, margin) < 0 or output + margin >= size:
            raise SessionError("输出预留和安全余量必须非负且合计小于窗口")
        return cls(size, output, margin)

    @property
    def trigger(self):
        return min((9 * self.window + 9) // 10, self.window - self.output - self.margin)

    @staticmethod
    def external_limit(size):
        return size * 15 // 100

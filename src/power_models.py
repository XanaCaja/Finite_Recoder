"""Confirmed model limits and decimal-to-register conversions; no device I/O."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class Quantity:
    unit: str
    step: Decimal
    rated_max: Decimal

    @property
    def maximum(self):
        return min(self.rated_max, self.step * 9999)

    @property
    def decimals(self):
        return max(0, -self.step.as_tuple().exponent)

    def encode(self, text):
        try:
            value = Decimal(str(text).strip())
        except (InvalidOperation, ValueError):
            raise ValueError("请输入有效数字") from None
        if not value.is_finite() or not 0 <= value <= self.maximum:
            raise ValueError(f"允许范围为 0～{self.maximum} {self.unit}")
        code = value / self.step
        if code != code.to_integral_value():
            raise ValueError(f"最小步进为 {self.step} {self.unit}，请修改输入值")
        return int(code)

    def decode(self, code):
        if type(code) is not int or not 0 <= code <= 9999:
            raise ValueError("原始编码必须为 0～9999 的整数")
        return self.step * code

    def format(self, code):
        value = self.decode(code)
        shown = f"{value:.{self.decimals}f}" if value else "0"
        return f"{shown} {self.unit}"


@dataclass(frozen=True)
class Model:
    name: str
    voltage: Quantity
    current: Quantity


def quantity(unit, step, maximum):
    return Quantity(unit, Decimal(step), Decimal(maximum))


MODELS = {
    "HSPY30-10": Model("HSPY30-10", quantity("V", "0.01", "30"), quantity("A", "0.01", "10")),
}
for rating in (1, 2, 3):
    name = f"HSPY300-0{rating}"
    MODELS[name] = Model(name, quantity("V", "0.1", "300"), quantity("A", "0.001", str(rating)))
    name = f"HSPY1000-00{rating}"
    MODELS[name] = Model(name, quantity("V", "0.1", "1000"), quantity("mA", "0.1", str(rating * 100)))
MODELS["HSPY1500-1A"] = Model("HSPY1500-1A", quantity("V", "1", "1500"), quantity("mA", "0.1", "1000"))

MODEL_NAMES = ("HSPY30-10", "HSPY300-01", "HSPY300-02", "HSPY300-03", "HSPY1000-001", "HSPY1000-002", "HSPY1000-003", "HSPY1500-1A")

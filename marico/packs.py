from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .data import Product

VOLUME = re.compile(r"(\d+(?:\.\d+)?) (ml|litre)")


def millilitres(amount: str, unit: str) -> int | None:
    quantity = Decimal(amount) * (1000 if unit == "litre" else 1)
    return int(quantity) if quantity == quantity.to_integral_value() and quantity > 0 else None


@dataclass(frozen=True)
class PackOption:
    quantities: tuple[tuple[str, int], ...]
    price: int


def compare_packs(products: dict[str, Product], inventory: dict[str, int], name: str,
                  target_ml: int) -> list[PackOption]:
    packs = []
    for product in products.values():
        available = inventory.get(product.sku, 0)
        if product.name != name or available < product.moq:
            continue
        size = VOLUME.fullmatch(product.pack)
        size_ml = millilitres(*size.groups()) if size else None
        if size_ml is not None and size_ml <= target_ml:
            packs.append((product, size_ml, min(available, target_ml // size_ml)))

    options = []
    # At each reachable volume retain the lowest billing price and break ties on pack count.
    # Process each SKU once so the available stock and MOQ apply to the entire option.
    best = {0: (0, 0, ())}
    for product, size, maximum in packs:
        if target_ml % size == 0 and product.moq <= target_ml // size <= maximum:
            count = target_ml // size
            options.append(PackOption(((product.sku, count),), product.price * count))
        next_best = best.copy()
        for volume, (price, units, quantities) in best.items():
            for count in range(product.moq, min(maximum, (target_ml - volume) // size) + 1):
                combined = volume + count * size
                entry = (price + count * product.price, units + count, quantities + ((product.sku, count),))
                if combined not in next_best or entry < next_best[combined]:
                    next_best[combined] = entry
        best = next_best
    if target_ml in best:
        price, _, quantities = best[target_ml]
        mixed = PackOption(quantities, price)
        if mixed not in options:
            options.append(mixed)
    return sorted(options, key=lambda option: (option.price, option.quantities))

"""Shopify integration — multi-tier price matching using Adjustable Pillow variants."""
from __future__ import annotations

import json
from typing import Any

import httpx

from .config import settings

_STOREFRONT_API_VERSION = "2024-10"
_STOREFRONT_TOKEN = settings.SHOPIFY_STOREFRONT_TOKEN

_VARIANTS_QUERY = """
query getProductVariants($id: ID!) {
  product(id: $id) {
    variants(first: 20) {
      edges {
        node {
          id
          price { amount }
        }
      }
    }
  }
}
"""

_CART_CREATE_MUTATION = """
mutation cartCreate($input: CartInput!) {
  cartCreate(input: $input) {
    cart {
      id
      checkoutUrl
    }
    userErrors { field message }
  }
}
"""


def _storefront_url() -> str:
    host = settings.SHOPIFY_STORE.strip().removeprefix("https://").removeprefix("http://")
    return f"https://{host}/api/{_STOREFRONT_API_VERSION}/graphql.json"


async def _graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "X-Shopify-Storefront-Access-Token": _STOREFRONT_TOKEN,
    }
    payload: dict[str, Any] = {"query": query}
    if variables:
        payload["variables"] = variables
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(_storefront_url(), json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        errors = data.get("errors")
        if errors:
            raise ValueError(str(errors))
        return data


async def get_tier_variants(product_gid: str) -> dict[float, str]:
    """Fetch product variants, return {price: variant_gid} map sorted by price desc."""
    data = await _graphql(_VARIANTS_QUERY, {"id": product_gid})
    variants = data["data"]["product"]["variants"]["edges"]
    tiers: dict[float, str] = {}
    for ve in variants:
        v = ve["node"]
        price = float(v["price"]["amount"])
        tiers[price] = v["id"]
    return dict(sorted(tiers.items(), reverse=True))  # highest first


def optimal_tier_combination(price: float, tiers: dict[float, str]) -> list[tuple[str, int]]:
    """
    Given a target price and a {price: variant_gid} map (sorted desc),
    return [(variant_gid, qty), ...] to match the price exactly.
    Uses a greedy algorithm: pick the largest tier that fits, repeat.
    """
    result: list[tuple[str, int]] = []
    remaining = round(price, 2)
    tier_prices = list(tiers.keys())

    while remaining > 0:
        best_price = None
        for tp in tier_prices:
            if tp <= remaining:
                best_price = tp
                break
        if best_price is None:
            # Can't match exactly — this shouldn't happen with 1 as lowest tier
            remaining = 0
            break
        qty = 1
        result.append((tiers[best_price], qty))
        remaining = round(remaining - best_price, 2)

    return result


async def create_checkout(
    product_gid: str,
    target_price: float,
    note: str = "",
) -> str:
    """Create a Shopify cart with optimal tier combination to match target_price."""
    tiers = await get_tier_variants(product_gid)
    lines = optimal_tier_combination(target_price, tiers)

    cart_input: dict[str, Any] = {
        "lines": [
            {"merchandiseId": variant_gid, "quantity": qty}
            for variant_gid, qty in lines
        ],
    }
    if note:
        cart_input["note"] = note

    data = await _graphql(_CART_CREATE_MUTATION, {"input": cart_input})
    cart_create = data.get("data", {}).get("cartCreate", {})
    user_errors = cart_create.get("userErrors", [])
    if user_errors:
        raise ValueError(str(user_errors))

    cart = cart_create.get("cart", {})
    checkout_url = cart.get("checkoutUrl")
    if not checkout_url:
        raise ValueError("No checkoutUrl in response")

    return str(checkout_url)


def format_tier_summary(price: float, tiers: dict[float, str]) -> str:
    """Return a human-readable summary of the tier breakdown."""
    lines = optimal_tier_combination(price, tiers)
    parts = []
    total = 0
    for variant_gid, qty in lines:
        # Find the price for this variant_gid
        price_map = {v: p for p, v in tiers.items()}
        tp = price_map.get(variant_gid, 0)
        total += tp * qty
        parts.append(f"{qty}x${tp}")
    return f"{' + '.join(parts)} = ${total:.2f}"

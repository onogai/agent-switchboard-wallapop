"""Ordinary search contract, normalization and projection.

No requests are made here. Native saved searches and the legacy Item model
deliberately retain their separate contracts.
"""
from __future__ import annotations

import datetime
import math
import re
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

from .config import WEB_BASE
from .http import ApiError
from .models import coordinate_pair, extract_images, listing_price

MAX_PAGES = 100
CATEGORY_CACHE_TTL = 3600
ORDERS = ("most_relevance", "newest", "price_low_to_high", "price_high_to_low", "closest", "modified")
CONDITIONS = ("un_opened", "in_box", "new", "as_good_as_new", "good", "fair", "has_given_it_all")
DetailLevel = Literal["minimal", "standard", "full"]
MINIMAL = (
    "id", "title", "description", "price", "currency", "distance_km",
    "category_id", "reserved", "sold",
)
STANDARD = MINIMAL + (
    "url", "city", "category_name", "created_at", "modified_at", "shippable",
    "condition", "brand", "is_refurbished", "has_warranty",
)
FULL = STANDARD + (
    "latitude", "longitude", "images", "user_id", "user_name", "is_top_profile",
    "taxonomy", "shipping", "bump", "discount", "favorited", "is_favoriteable",
)
PRESETS = {"minimal": MINIMAL, "standard": STANDARD, "full": FULL}


class SearchDiagnostics(TypedDict):
    duplicates_removed: int
    outside_radius_removed: int
    unknown_location_removed: int


class SearchResult(TypedDict):
    ok: bool
    items: list[dict[str, Any]]
    count: int
    pages_scanned: int
    has_more: bool
    next_cursor: str | None
    diagnostics: SearchDiagnostics


def projection(detail_level: str, fields: list[str] | None) -> tuple[str, ...]:
    if detail_level not in PRESETS:
        raise ValueError("detail_level must be minimal, standard or full")
    if fields is None:
        return PRESETS[detail_level]
    if not isinstance(fields, list) or not fields:
        raise ValueError("fields must be a non-empty array")
    for field in fields:
        if not isinstance(field, str) or field not in FULL:
            raise ValueError(f"unknown search projection field: {field!r}")
    if len(set(fields)) != len(fields):
        raise ValueError("fields must not contain duplicates")
    return tuple(fields)


def project(record: dict, fields: tuple[str, ...]) -> dict:
    return {field: record[field] for field in fields}


def positive_id(value: Any) -> bool:
    return type(value) is int and value > 0


def finite_number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def validate_cursor(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("cursor must be a non-empty opaque string")
    return value


def parse_page(payload: Any) -> tuple[list[dict], str | None]:
    """Parse the observed data.items/meta.next_page response.

    Also accept the older explicitly captured data.section.items shape;
    do not recursively discover unrelated arrays or cursor fields.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ApiError("search response missing data object")
    data = payload["data"]
    if "items" in data:
        items = data["items"]
    elif isinstance(data.get("section"), dict):
        items = data["section"].get("items")
    else:
        items = None
    if not isinstance(items, list):
        raise ApiError("search response missing or malformed items array")
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            raise ApiError("search response contains invalid listing record (missing stable id)")
    meta = payload.get("meta")
    if "meta" in payload and not isinstance(meta, dict):
        raise ApiError("search response malformed meta object")
    if isinstance(meta, dict) and "next_page" in meta:
        cursor = meta["next_page"]
        if "next_page" in data and data["next_page"] != cursor:
            raise ApiError("search response contains conflicting continuation cursors")
    else:
        cursor = data.get("next_page")
    try:
        return items, validate_cursor(cursor)
    except ValueError as exc:
        raise ApiError("search response contains invalid continuation cursor") from exc


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _text(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, dict):
            value = value.get("original") or value.get("value") or value.get("text") or value.get("title")
        if isinstance(value, str) and value.strip():
            return value
    return None


def _bool(*values: Any) -> bool | None:
    for value in values:
        if isinstance(value, dict):
            value = value.get("flag", value.get("value"))
        if isinstance(value, bool):
            return value
    return None


def _id(value: Any) -> int | None:
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    return value if positive_id(value) else None


def _timestamp(value: Any) -> int | None:
    """Unix milliseconds; unknown or timezone-free timestamps remain null."""
    try:
        if isinstance(value, str):
            if value.isdecimal():
                value = int(value)
            else:
                dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
                return int(dt.timestamp() * 1000) if dt.tzinfo is not None else None
        if finite_number(value) and value >= 0:
            return int(value * 1000 if value < 100_000_000_000 else value)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _public_url(raw: dict) -> str | None:
    for value in (raw.get("share_url"), raw.get("shareUrl")):
        if isinstance(value, str):
            try:
                parsed = urlsplit(value)
            except ValueError:
                continue
            if (parsed.scheme == "https" and parsed.netloc in ("es.wallapop.com", "wallapop.com", "www.wallapop.com")
                    and re.fullmatch(r"/item/[^/?#]+-\d+", parsed.path)):
                return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    slug = _text(raw.get("web_slug"), raw.get("slug"))
    if slug and re.fullmatch(r"[^/?#]+-\d+", slug):
        return f"{WEB_BASE}/item/{slug}"
    return None


def _currency(raw: dict) -> str | None:
    price = _obj(raw.get("price"))
    return _text(price.get("currency"), _obj(price.get("cash")).get("currency"),
                 _obj(price.get("full")).get("currency"), raw.get("currency"))


def _shipping(raw: dict) -> bool | None:
    shipping = _obj(raw.get("shipping"))
    item = shipping.get("item_is_shippable")
    user = shipping.get("user_allows_shipping")
    if item is False or user is False:
        return False
    if item is True and user is True:
        return True
    return None


def normalize_search_item(raw: dict, center: tuple[float, float] | None) -> dict:
    location = _obj(raw.get("location"))
    coords = coordinate_pair(location.get("latitude"), location.get("longitude"))
    distance = None
    if center is not None and coords is not None:
        lat1, lon1 = map(math.radians, center)
        lat2, lon2 = map(math.radians, coords)
        a = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
        distance = 6371.0088 * 2 * math.asin(math.sqrt(max(0.0, min(1.0, a))))
    flags, attrs, user = (_obj(raw.get(key)) for key in ("flags", "type_attributes", "user"))
    taxonomy = raw.get("taxonomy")
    nodes = [node for node in taxonomy if isinstance(node, dict)] if isinstance(taxonomy, list) else []
    category_id = _id(raw.get("category_id"))
    if category_id is None and nodes:
        category_id = _id(nodes[-1].get("id"))
    category_name = _text(raw.get("category_name"))
    if category_name is None and category_id is not None:
        category_name = next((_text(node.get("name")) for node in nodes if _id(node.get("id")) == category_id), None)
    return {
        "id": raw["id"],
        "title": _text(raw.get("title")),
        "description": _text(raw.get("description")),
        "price": listing_price(raw),
        "currency": _currency(raw),
        "distance_km": distance,
        "category_id": category_id,
        "reserved": _bool(raw.get("reserved"), raw.get("is_reserved"), flags.get("reserved")),
        "sold": _bool(raw.get("sold"), raw.get("is_sold"), flags.get("sold")),
        "url": _public_url(raw),
        "city": _text(raw.get("city"), location.get("city")),
        "category_name": category_name,
        "created_at": _timestamp(raw.get("created_at")),
        "modified_at": _timestamp(raw.get("modified_at")),
        "shippable": _shipping(raw),
        "condition": _text(raw.get("condition"), attrs.get("condition")),
        "brand": _text(raw.get("brand"), attrs.get("brand")),
        "is_refurbished": _bool(raw.get("is_refurbished")),
        "has_warranty": _bool(raw.get("has_warranty")),
        "latitude": coords[0] if coords is not None else None,
        "longitude": coords[1] if coords is not None else None,
        "images": extract_images(raw) if isinstance(raw.get("images"), list) else None,
        "user_id": _text(raw.get("user_id"), raw.get("userId"), user.get("id")),
        "user_name": _text(raw.get("user_name"), user.get("micro_name"), user.get("name")),
        "is_top_profile": _bool(raw.get("is_top_profile"), user.get("is_top_profile")),
        "taxonomy": taxonomy if isinstance(taxonomy, list) else None,
        "shipping": raw.get("shipping") if isinstance(raw.get("shipping"), dict) else None,
        "bump": raw.get("bump"),
        "discount": raw.get("discount"),
        "favorited": _bool(raw.get("favorited")),
        "is_favoriteable": _bool(raw.get("is_favoriteable")),
    }


def validate_search_criteria(*, keywords=None, category_id=None, subcategory_ids=None,
                             latitude=None, longitude=None, conditions=None, min_price=None,
                             max_price=None, ship_only=False, max_distance_km=None):
    """Validate ordinary filters locally; category catalogue resolution stays in the client."""
    if keywords is not None and not isinstance(keywords, str):
        raise ValueError("keywords must be a string")
    if latitude is None and longitude is None:
        center = None
    elif finite_number(latitude) and finite_number(longitude):
        center = coordinate_pair(latitude, longitude)
        if center is None:
            raise ValueError("invalid geographic coordinates")
    else:
        raise ValueError("latitude and longitude must be supplied together")
    if max_distance_km is not None:
        if not finite_number(max_distance_km) or max_distance_km <= 0 or center is None:
            raise ValueError("max_distance_km must be finite and positive and requires coordinates")
    for value in (min_price, max_price):
        if value is not None and (not finite_number(value) or value < 0):
            raise ValueError("prices must be finite and non-negative")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ValueError("min_price must not exceed max_price")
    if type(ship_only) is not bool:
        raise ValueError("ship_only must be a boolean")
    if conditions is not None and (not isinstance(conditions, list) or not conditions
                                   or any(c not in CONDITIONS for c in conditions)):
        raise ValueError("conditions must be a non-empty array of supported values")
    if category_id is not None and not positive_id(category_id):
        raise ValueError("category_id must be a positive integer")
    if subcategory_ids is not None and (not isinstance(subcategory_ids, list) or not subcategory_ids
                                        or not all(positive_id(i) for i in subcategory_ids)):
        raise ValueError("subcategory_ids must be a non-empty array of positive integers")
    return center

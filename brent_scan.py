import json
import math
import re
from datetime import datetime, timezone, timedelta

import requests
from bs4 import BeautifulSoup


BARREL_LITERS = 158.987294928
VAT_RATE = 0.20
DENSITY = {"diesel": 0.845, "gasoline": 0.775}
CIF_MED_URLS = {
    "diesel": "https://commodityscope.com/markets/ulsd-10ppm-mediterranean-cif",
    "gasoline": "https://commodityscope.com/markets/gasoline-10ppm-mediterranean-cif",
}
YAHOO_URLS = [
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
    "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}",
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PetrolPiyasasiTakip/3.0)",
    "Accept": "text/html,application/json,text/plain,*/*",
}
MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def _num(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except Exception:
        return None


def _fetch_chart(symbol, range_name="1mo", interval="1d"):
    last_error = None
    for template in YAHOO_URLS:
        try:
            r = requests.get(
                template.format(symbol=requests.utils.quote(symbol, safe="")),
                params={"interval": interval, "range": range_name, "includePrePost": "false"},
                headers=HEADERS,
                timeout=10,
            )
            r.raise_for_status()
            payload = r.json()
            result = (((payload or {}).get("chart") or {}).get("result") or [None])[0]
            if not result:
                raise ValueError("Yahoo Finance sonucu boş")
            meta = result.get("meta") or {}
            timestamps = result.get("timestamp") or []
            closes = (((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
            history = []
            for ts, close in zip(timestamps, closes):
                value = _num(close)
                if value is not None:
                    history.append({"timestamp": int(ts), "price": value})
            current = _num(meta.get("regularMarketPrice"))
            if current is None and history:
                current = history[-1]["price"]
            # chartPreviousClose refers to the start of the requested range,
            # not yesterday. Use the last completed daily bar before the quote.
            market_time = meta.get("regularMarketTime") or (history[-1]["timestamp"] if history else None)
            if current is None or current <= 0 or not market_time:
                raise ValueError("Güncel fiyat veya piyasa zamanı bulunamadı")
            market_day = datetime.fromtimestamp(market_time, timezone.utc).date()
            completed = [h for h in history
                         if datetime.fromtimestamp(h["timestamp"], timezone.utc).date() < market_day]
            previous = completed[-1]["price"] if completed else _num(meta.get("previousClose"))
            if previous is not None and previous <= 0:
                previous = None
            return {
                "symbol": symbol,
                "price": current,
                "previous_close": previous,
                "market_time": market_time,
                "history": history,
            }
        except Exception as exc:
            last_error = exc
    raise RuntimeError(str(last_error)[:240] if last_error else "Yahoo Finance erişilemedi")


def _parse_english_date(value):
    raw = (value or "").strip()
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})", raw, re.I)
    if m:
        month = MONTHS.get(m.group(2).casefold())
        if month:
            return datetime(int(m.group(3)), month, int(m.group(1)), 23, 59, tzinfo=timezone.utc)
    m = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", raw)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), 23, 59, tzinfo=timezone.utc)
    return None


def _parse_cif_med(html, fuel_key):
    """Read the published spot assessment and its prior observation.

    CommodityScope changed /prices pages to /markets in November 2026.
    Use the dated spot table, rather than the old descriptive prose or
    any forward curve, related-market table, or monthly average.
    """
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    latest = re.search(
        r"Latest assessment\s+([\d,.]+)\s*USD/mt\s+(\d{1,2}\s+[A-Za-z]+\s+20\d{2})",
        text, re.I,
    )
    if latest:
        price_text, date_text = latest.groups()
    else:
        price_match = re.search(r"latest indicative .*? assessment is\s*([\d,.]+)\s*USD/mt", text, re.I)
        date_match = re.search(r"dated\s+(\d{1,2}\s+[A-Za-z]+\s+20\d{2})", text, re.I)
        price_match = price_match or re.search(r"(?:Assessed Mid \(mt\)|CommodityScope Assessment)\s*\$?([\d,.]+)", text, re.I)
        date_match = date_match or re.search(r"Assessment date\s+(\d{1,2}\s+[A-Za-z]+\s+20\d{2})", text, re.I)
        if not price_match or not date_match:
            raise ValueError("CIF Med fiyatı veya tarihi ayrıştırılamadı")
        price_text, date_text = price_match.group(1), date_match.group(1)
    price = _num(price_text.replace(",", ""))
    at = _parse_english_date(date_text)
    if not at or price is None or price <= 0:
        raise ValueError("Geçersiz CIF Med fiyatı veya tarihi")

    # The spot table has Date / Low / High / Mid columns, unlike the
    # forward and related-market tables. Match the published latest row
    # to the headline before accepting a previous value.
    previous_at = previous_price = None
    for table in soup.find_all("table"):
        daily = {}
        indexes = None
        for tr in table.find_all("tr"):
            cells = [re.sub(r"\s+", " ", x.get_text(" ", strip=True)).strip()
                     for x in tr.find_all(["th", "td"])]
            headers = [re.sub(r"\s*\(.*?\)\s*", "", c).casefold() for c in cells]
            if all(col in headers for col in ("date", "low", "high", "mid")):
                indexes = {col: headers.index(col) for col in ("date", "mid")}
                continue
            if not indexes or len(cells) <= max(indexes.values()):
                continue
            dt = _parse_english_date(cells[indexes["date"]])
            mid = _num(cells[indexes["mid"]].replace("$", "").replace(",", ""))
            if dt and mid is not None and mid > 0:
                daily[dt] = mid
        if at not in daily or abs(daily[at] - price) > 0.011:
            continue
        older = [dt for dt in daily if dt < at]
        if older:
            previous_at = max(older)
            previous_price = daily[previous_at]
            break

    # Legacy pages published an explicit previous-assessment delta.
    if previous_price is None and not latest:
        move = re.search(
            r"dated\s+\d{1,2}\s+[A-Za-z]+\s+20\d{2}\s*,\s*(up|down)\s*\$?([\d,.]+)\s+from the previous daily assessment\s*\(([^)]+)\)",
            text, re.I,
        )
        if move:
            delta = float(move.group(2).replace(",", ""))
            previous_price = price - delta if move.group(1).casefold() == "up" else price + delta
            previous_at = _parse_english_date(move.group(3))

    if previous_price is None or previous_price <= 0 or not previous_at or previous_at >= at:
        raise ValueError("Önceki CIF Med günlük değerlendirmesi doğrulanamadı")
    return {
        "fuel_key": fuel_key,
        "price_usd_mt": price,
        "assessment_at": at,
        "assessment_date": at.date().isoformat(),
        "previous_price_usd_mt": round(previous_price, 4),
        "previous_assessment_at": previous_at,
        "previous_assessment_date": previous_at.date().isoformat(),
        "daily_change_usd_mt": round(price - previous_price, 4),
        "url": CIF_MED_URLS[fuel_key],
        "source": "CommodityScope · CIF Med indicative",
    }


def _fetch_cif_med(fuel_key):
    r = requests.get(CIF_MED_URLS[fuel_key], headers=HEADERS, timeout=10)
    r.raise_for_status()
    return _parse_cif_med(r.text, fuel_key)


def _price_at_or_before(quote, target_dt):
    history = (quote or {}).get("history") or []
    if not history:
        return None
    target_ts = int(target_dt.timestamp())
    eligible = [x for x in history if int(x.get("timestamp") or 0) <= target_ts]
    if eligible:
        point = max(eligible, key=lambda x: x["timestamp"])
        if target_ts - int(point["timestamp"]) <= 4 * 86400:
            return float(point["price"])
    return None


def _pressure_label(impact):
    magnitude = abs(float(impact or 0))
    if magnitude < 0.15:
        return "flat", "Belirgin zam/indirim baskısı yok"
    if impact > 0:
        return ("up", "Hafif zam baskısı") if magnitude < 0.50 else ("up", "Zam baskısı")
    return ("down", "Hafif indirim baskısı") if magnitude < 0.50 else ("down", "İndirim baskısı")


def _signed_expectation(expectation_data, fuel_key):
    item = next(
        (x for x in (expectation_data or {}).get("items") or [] if x.get("fuel_key") == fuel_key),
        None,
    )
    if not item or item.get("status") not in {"up", "down"} or item.get("amount") is None:
        return None
    domains = {x.get("domain") for x in item.get("sources_detail") or []
               if isinstance(x, dict) and x.get("domain")}
    if len(domains) < 2 or int(item.get("confirmation_count") or 0) < 2:
        return None
    amount = abs(float(item.get("amount") or 0))
    signed = amount if item.get("status") == "up" else -amount
    return {
        "status": item.get("status"),
        "signed_amount": signed,
        "amount": amount,
        "confirmation_count": int(item.get("confirmation_count") or 0),
        "source": item.get("source"),
        "url": item.get("url"),
        "effective_date": item.get("effective_date"),
    }


def _compare_model(model_value, expectation):
    if not expectation:
        return {"available": False, "label": "Haber beklentisi yok", "status": "none"}
    expected = float(expectation["signed_amount"])
    model = float(model_value or 0)
    same_direction = expected * model > 0
    diff = round(model - expected, 2)
    abs_diff = abs(diff)
    if not same_direction:
        label, status = "Yön farklı", "low"
    elif abs_diff <= 0.35:
        label, status = "Yüksek uyum", "high"
    elif abs_diff <= 0.80:
        label, status = "Yakın", "medium"
    else:
        label, status = "Aynı yön, tutar farklı", "low"
    return {
        "available": True,
        "label": label,
        "status": status,
        "model_tl_l": round(model, 2),
        "expectation_tl_l": round(expected, 2),
        "difference_tl_l": diff,
        "confirmation_count": expectation.get("confirmation_count", 0),
        "source": expectation.get("source"),
        "url": expectation.get("url"),
        "effective_date": expectation.get("effective_date"),
    }


def _cif_nowcast_model(fuel_key, fuel_label, cif, brent, fx, expectation):
    at = cif["assessment_at"]
    previous_at = cif["previous_assessment_at"]
    current_cif = float(cif["price_usd_mt"])
    previous_cif = float(cif["previous_price_usd_mt"])
    density = DENSITY[fuel_key]

    fx_current_assessment = _price_at_or_before(fx, at)
    fx_previous_assessment = _price_at_or_before(fx, previous_at)
    if not fx_current_assessment or not fx_previous_assessment:
        raise ValueError("CIF Med değerlendirme tarihlerine ait USD/TL geçmişi yok")

    current_product_cost = current_cif * fx_current_assessment * density / 1000.0
    previous_product_cost = previous_cif * fx_previous_assessment * density / 1000.0
    calculated_impact = (current_product_cost - previous_product_cost) * (1.0 + VAT_RATE)
    estimate_status, estimate_label = _pressure_label(calculated_impact)

    # Brent is not allowed to rewrite the already-published CIF daily estimate.
    # It is used only to show pressure for the NEXT still-unpublished pricing cycle.
    brent_at_assessment = _price_at_or_before(brent, at)
    brent_now = float(brent["price"]) if brent else None
    fx_now = float(fx["price"])
    next_cif_nowcast = next_cycle_signal = None
    next_status, next_label = "unavailable", "Brent geçmişi veya fiyatı alınamadı"
    if brent_at_assessment and brent_now:
        next_cif_nowcast = current_cif * brent_now / brent_at_assessment
        next_product_cost = next_cif_nowcast * fx_now * density / 1000.0
        next_cycle_signal = (next_product_cost - current_product_cost) * (1.0 + VAT_RATE)
        next_status, next_label = _pressure_label(next_cycle_signal)

    comparison = _compare_model(calculated_impact, expectation)

    return {
        "fuel_key": fuel_key,
        "fuel": fuel_label,
        "status": estimate_status,
        "label": estimate_label,
        "market_estimate_tl_l": round(calculated_impact, 2),
        "estimated_impact_tl_l": round(calculated_impact, 2),
        "calculated_estimate_tl_l": round(calculated_impact, 2),
        "cif_daily_change_usd_mt": round(current_cif - previous_cif, 2),
        "estimate_basis": f"CIF Med {cif['previous_assessment_date']} → {cif['assessment_date']} + USD/TL",
        "basis": f"son iki yayımlanmış CIF Med değerlendirmesi",
        "baseline_at": previous_at.isoformat(),
        "cif_med_previous_usd_mt": round(previous_cif, 2),
        "cif_med_price_usd_mt": round(current_cif, 2),
        "fx_previous_assessment": round(fx_previous_assessment, 4),
        "fx_current_assessment": round(fx_current_assessment, 4),
        "previous_product_cost_tl_l": round(previous_product_cost, 3),
        "current_product_cost_tl_l": round(current_product_cost, 3),
        "next_cycle_signal_tl_l": round(next_cycle_signal, 2) if next_cycle_signal is not None else None,
        "next_cycle_status": next_status,
        "next_cycle_label": next_label,
        "next_cif_nowcast_usd_mt": round(next_cif_nowcast, 2) if next_cif_nowcast is not None else None,
        "brent_at_assessment_usd_bbl": round(brent_at_assessment, 4) if brent_at_assessment is not None else None,
        "brent_now_usd_bbl": round(brent_now, 4) if brent_now is not None else None,
        "comparison": comparison,
        "source": cif["source"],
        "source_url": cif["url"],
        "note": (
            "Ana Türkiye tahmini son iki gerçek CIF Med günlük değerlendirmesinin USD/TL ile TL/litreye çevrilmiş farkıdır. "
            "Brent'in 10 dakikalık hareketi ana tahmini değiştirmez; yalnız bir sonraki fiyatlama dönemi baskısını gösterir. "
            "Haber beklentisi de yalnız karşılaştırma amacıyla kullanılır."
        ),
    }


def scan_brent(saved=None, price_data=None, expectation_data=None):
    saved = saved if isinstance(saved, dict) else {}
    expectation_data = expectation_data if isinstance(expectation_data, dict) else {}
    now = datetime.now(timezone.utc)
    sources = []
    quotes = {}
    for key, symbol, label in (("brent", "BZ=F", "Yahoo Finance · Brent BZ=F"),
                               ("usdtry", "TRY=X", "Yahoo Finance · USD/TRY")):
        try:
            quote = _fetch_chart(symbol)
            quote_time = datetime.fromtimestamp(quote["market_time"], timezone.utc)
            if now - quote_time > timedelta(days=4) or quote_time > now + timedelta(hours=1):
                raise ValueError("Piyasa fiyatının zamanı güncel değil")
            quotes[key] = quote
            sources.append({"source": label, "ok": True, "market_time": quote_time.isoformat()})
        except Exception as exc:
            sources.append({"source": label, "ok": False, "error": str(exc)[:180]})

    cif = {}
    for fuel_key, label in (("diesel", "CIF Med ULSD"), ("gasoline", "CIF Med Benzin")):
        try:
            assessment = _fetch_cif_med(fuel_key)
            age = (now.date() - assessment["assessment_at"].date()).days
            # Allow weekends/holidays; never present old records as today's data.
            if not 0 <= age <= 7:
                raise ValueError("Son CIF Med değerlendirmesi güncel değil")
            cif[fuel_key] = assessment
            sources.append({"source": f"CommodityScope · {label}", "ok": True,
                            "assessment_date": assessment["assessment_date"]})
        except Exception as exc:
            sources.append({"source": f"CommodityScope · {label}", "ok": False, "error": str(exc)[:180]})

    brent, fx = quotes.get("brent"), quotes.get("usdtry")
    models = {}
    model_errors = {}
    for fuel_key, label in (("diesel", "MOTORİN"), ("gasoline", "BENZİN")):
        if not fx or fuel_key not in cif:
            model_errors[fuel_key] = "Güncel CIF Med veya USD/TL verisi yok"
            continue
        try:
            models[fuel_key] = _cif_nowcast_model(
                fuel_key, label, cif[fuel_key], brent, fx, _signed_expectation(expectation_data, fuel_key))
        except Exception as exc:
            model_errors[fuel_key] = str(exc)[:180]

    def public_quote(key, field, prev_field):
        quote = quotes.get(key)
        if not quote:
            return {}
        current, previous = quote["price"], quote.get("previous_close")
        return {field: round(current, 4),
                prev_field: round(previous, 4) if previous else None,
                "change_percent": round((current / previous - 1) * 100, 3) if previous else None,
                "market_time": datetime.fromtimestamp(quote["market_time"], timezone.utc).isoformat(),
                "symbol": quote["symbol"]}

    brent_public = public_quote("brent", "price_usd_bbl", "previous_close_usd_bbl")
    fx_public = public_quote("usdtry", "rate", "previous_close")
    if brent_public:
        brent_public["quote_type"] = "delayed_futures_quote"
        prev = brent_public["previous_close_usd_bbl"]
        brent_public["change_usd"] = round(brent_public["price_usd_bbl"] - prev, 4) if prev else None
    active = max(models.values(), key=lambda x: abs(x["estimated_impact_tl_l"])) if models else None
    turkey_model = {
        "status": active["status"], "label": active["label"],
        "estimated_pump_impact_tl_l": active["estimated_impact_tl_l"],
        "fuel_key": active["fuel_key"], "basis": active["basis"],
        "formula": "(güncel CIF Med × güncel değerlendirme kuru − önceki CIF Med × önceki değerlendirme kuru) × yoğunluk × KDV",
        "note": "Ana tahmin CIF Med ve USD/TL farkından hesaplanır; Brent yalnız sonraki fiyatlama baskısını gösterir.",
    } if active else {}
    crude_context = {}
    if brent and fx and brent.get("previous_close") and fx.get("previous_close"):
        crude_now = brent["price"] * fx["price"] / BARREL_LITERS
        crude_prev = brent["previous_close"] * fx["previous_close"] / BARREL_LITERS
        crude_impact = (crude_now - crude_prev) * (1.0 + VAT_RATE)
        status, label = _pressure_label(crude_impact)
        crude_context = {"status": status, "label": label, "daily_theoretical_impact_tl_l": round(crude_impact, 2)}
    history = list(saved.get("history") or [])
    if brent and fx:
        history.append({"timestamp": now.isoformat(), "brent_usd": brent_public["price_usd_bbl"],
                        "usdtry": fx_public["rate"],
                        "diesel_model_tl_l": models.get("diesel", {}).get("estimated_impact_tl_l"),
                        "gasoline_model_tl_l": models.get("gasoline", {}).get("estimated_impact_tl_l")})
    return {
        "updated_at": now.isoformat(),
        "live_ok": bool(brent and fx and len(models) == 2),
        "brent": brent_public, "usdtry": fx_public,
        "cif_med": {key: {k: v for k, v in row.items() if k not in {"assessment_at", "previous_assessment_at"}}
                    for key, row in cif.items()},
        "fuel_models": models, "model_errors": model_errors, "turkey_model": turkey_model,
        "brent_only_context": crude_context,
        "history": history[-1008:], "sources": sources, "version": 6,
    }


if __name__ == "__main__":
    print(json.dumps(scan_brent(), ensure_ascii=False, indent=2))

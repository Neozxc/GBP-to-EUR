"""Find the GBP->EUR option that delivers the most euros and alert via ntfy."""
import csv
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HISTORY = Path("history.csv")
FIELDS = ["time", "amount", "source", "provider", "eur"]


def get_json(url, token=None):
    headers = {"User-Agent": "gbp-eur-alert", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def provider_offers(amount):
    """Return [(eur_received, provider, fee_gbp, rate)], best first."""
    query = urllib.parse.urlencode(
        {"sourceCurrency": "GBP", "targetCurrency": "EUR", "sendAmount": amount})
    token = os.getenv("WISE_API_TOKEN")
    for base in ("https://api.wise.com/2026Q3/comparisons",
                 "https://api.wise.com/v3/comparisons"):
        try:
            data = get_json(f"{base}?{query}", token)
            offers = [
                (q["receivedAmount"], p["name"], q["fee"], q["rate"])
                for p in data["providers"] for q in p["quotes"]
                if q.get("receivedAmount")
            ]
            if offers:
                return sorted(offers, reverse=True)
        except Exception as error:
            print(f"{base} failed: {error}")
    return []


def mid_market_rate():
    url = "https://api.frankfurter.dev/v1/latest?base=GBP&symbols=EUR"
    return get_json(url)["rates"]["EUR"]


def load_history():
    if not HISTORY.exists():
        return []
    with HISTORY.open() as f:
        return list(csv.DictReader(f))


def notify(title, message, priority):
    request = urllib.request.Request(
        f"https://ntfy.sh/{os.environ['NTFY_TOPIC']}",
        data=message.encode(),
        headers={"Title": title, "Priority": priority, "Tags": "euro"},
    )
    urllib.request.urlopen(request, timeout=30).close()


def main():
    if not os.getenv("NTFY_TOPIC"):
        raise SystemExit("Add the NTFY_TOPIC secret first.")

    amount = float(os.getenv("SEND_AMOUNT") or 1000)
    offers = provider_offers(amount)

    if offers:
        source = "providers"
        best_eur, provider = offers[0][0], offers[0][1]
        lines = [f"{name}: EUR {eur:,.2f} (fee GBP {fee:.2f}, rate {rate:.4f})"
                 for eur, name, fee, rate in offers[:4]]
    else:
        source, provider = "mid-market", "mid-market"
        rate = mid_market_rate()
        best_eur = amount * rate
        lines = [f"Provider quotes unavailable. Mid-market rate: {rate:.4f}",
                 "This excludes fees and markup. Check your provider."]

    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    history = load_history()
    # Only compare like with like
    same = [r for r in history
            if float(r["amount"]) == amount and r["source"] == source]

    daily_best = {}
    cutoff = (now - timedelta(days=30)).date().isoformat()
    for row in same:
        day = row["time"][:10]
        if cutoff <= day < today:
            daily_best[day] = max(float(row["eur"]), daily_best.get(day, 0))
    past = sorted(daily_best.values())
    today_values = [float(r["eur"]) for r in same if r["time"][:10] == today]

    good = []
    if len(past) >= 5:
        beaten = sum(v < best_eur for v in past) / len(past)
        if beaten >= 0.8:
            good.append(f"better than {beaten:.0%} of the last {len(past)} days")
    target = os.getenv("TARGET_RATE")
    if target and best_eur / amount >= float(target):
        good.append(f"reached your target of {float(target):.4f}")

    first_today = not today_values
    # Re-alert on the same day only if it improved by 0.1% or more
    improved = first_today or best_eur >= max(today_values) * 1.001
    forced = os.getenv("FORCE_NOTIFY") == "true"

    title = f"GBP {amount:,.0f} -> EUR {best_eur:,.2f} ({provider})"
    title = title.encode("ascii", "ignore").decode()
    message = "\n".join(lines)

    if good and (improved or forced):
        notify(title, "GOOD TIME TO SEND: " + "; ".join(good) + "\n" + message, "high")
    elif first_today or forced:
        notify(title, message, "default")
    print(title, message, sep="\n")

    history.append({"time": now.isoformat(timespec="seconds"), "amount": amount,
                    "source": source, "provider": provider,
                    "eur": round(best_eur, 2)})
    with HISTORY.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(history[-2000:])


if __name__ == "__main__":
    main()

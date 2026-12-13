import json
import urllib.error
import urllib.request
import smtplib
import os
import ssl
from html import escape
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timezone, timedelta

import weather_data

FORECAST_V2_URL = "https://api-open.data.gov.sg/v2/real-time/api/two-hr-forecast"
RAINFALL_V2_URL = "https://api-open.data.gov.sg/v2/real-time/api/rainfall"
FORECAST_URL = "https://api.data.gov.sg/v1/environment/2-hour-weather-forecast"
RAINFALL_URL = "https://api.data.gov.sg/v1/environment/rainfall"

# Public NEA areas and station IDs. Personal addresses do not belong here.
FORECAST_AREAS = {"Bukit Timah": "Bukit Timah", "City": "City"}
RAINFALL_STATIONS = {
    "S905": {"name": "S905", "location": "Bukit Timah"},
    "S108": {"name": "S108", "location": "City"},
}
RAIN_KEYWORDS = ["rain", "showers", "thundery", "thunder", "drizzle", "storm"]
COOLDOWN_MINUTES = 30
API_RETRIES = 3
API_RETRY_DELAY_SECONDS = 2
SMTP_TIMEOUT_SECONDS = 20
STATE_FILE = "rain_state.json"
SGT = timezone(timedelta(hours=8))


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SG-Rain-Alert/2.0"})
    last_error = None
    for attempt in range(1, API_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt == API_RETRIES:
                break
            delay = API_RETRY_DELAY_SECONDS * attempt
            print(f"  API request failed (attempt {attempt}/{API_RETRIES}); retrying in {delay}s: {exc}")
            time.sleep(delay)

    raise RuntimeError(f"Weather API unavailable after {API_RETRIES} attempts: {url}") from last_error


def weather_responses(primary, fallback):
    # The caller stops consuming this iterator as soon as it has all required rows.
    for url in (primary, fallback):
        try:
            yield fetch_json(url)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"::warning title=Weather endpoint unavailable::{type(exc).__name__}")


def check_realtime_rainfall():
    observed = {}
    for data in weather_responses(RAINFALL_URL, RAINFALL_V2_URL):
        for station, stamp, value in weather_data.rainfall(data, RAINFALL_STATIONS, datetime.now(SGT)):
            if station not in observed or stamp > observed[station][0]:
                observed[station] = (stamp, value)
        if len(observed) == len(RAINFALL_STATIONS):
            break

    if not observed:
        raise ValueError("No fresh readings for configured rainfall stations")
    missing = RAINFALL_STATIONS.keys() - observed.keys()
    if missing:
        print(f"::warning title=Missing rainfall stations::{', '.join(sorted(missing))}")
    rows = []
    times = {}
    for station, info in RAINFALL_STATIONS.items():
        if station not in observed:
            continue
        stamp, value = observed[station]
        times[station] = stamp.astimezone(SGT).isoformat()
        rows.append({"station_id": station, "station_name": info["name"],
                     "location": info["location"], "rainfall_mm": value})
    timestamp = (next(iter(times.values())) if len(set(times.values())) == 1
                 else ", ".join(f"{key} {value}" for key, value in times.items()))
    return [row for row in rows if row["rainfall_mm"] > 0], rows, timestamp


def check_forecast():
    periods = {}
    for data in weather_responses(FORECAST_URL, FORECAST_V2_URL):
        for period, area, text in weather_data.forecasts(data, FORECAST_AREAS, datetime.now(SGT)):
            periods.setdefault(period, {}).setdefault(area, text)
        if any(len(rows) == len(FORECAST_AREAS) for rows in periods.values()):
            break

    if not periods:
        raise ValueError("No current forecast for configured areas")
    # Do not label forecasts from different windows as a single period.
    start, end = max(periods, key=lambda period: (len(periods[period]), period[0]))
    forecasts = periods[(start, end)]
    missing = FORECAST_AREAS.keys() - forecasts.keys()
    if missing:
        print(f"::warning title=Missing forecast areas::{', '.join(sorted(missing))}")
    rows = [{"area": area, "location": location, "forecast": forecasts[area]}
            for area, location in FORECAST_AREAS.items() if area in forecasts]
    alerts = [row for row in rows if any(kw in row["forecast"].lower() for kw in RAIN_KEYWORDS)]
    return alerts, rows, {"start": start.astimezone(SGT).isoformat(), "end": end.astimezone(SGT).isoformat()}


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"last_email_ts": 0}
    except (ValueError, UnicodeError):
        state = None
    last = state.get("last_email_ts") if isinstance(state, dict) else None
    if not weather_data.number(last) or not 0 <= last <= time.time():
        print("::warning title=Invalid cooldown state::Ignoring unusable alert timestamp")
        return {"last_email_ts": 0}
    return {"last_email_ts": last}


def save_state(state):
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def is_in_cooldown(state):
    last = state.get("last_email_ts", 0)
    return weather_data.number(last) and last > 0 and 0 <= time.time() - last < COOLDOWN_MINUTES * 60


def build_html(rainfall_alerts, forecast_alerts, rainfall_ts, valid_period):
    now_sgt = datetime.now(SGT).strftime("%Y-%m-%d %H:%M SGT")

    rainfall_rows = ""
    for a in rainfall_alerts:
        rainfall_rows += f"""
        <tr>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;font-weight:600;">{escape(a['location'])}</td>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;">{escape(a['station_name'])}</td>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;color:#d32f2f;font-weight:700;">{a['rainfall_mm']} mm</td>
        </tr>"""

    forecast_rows = ""
    for a in forecast_alerts:
        forecast_rows += f"""
        <tr>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;font-weight:600;">{escape(a['location'])}</td>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;">{escape(a['area'])}</td>
            <td style="padding:10px 14px;border-bottom:1px solid #e0e0e0;color:#d32f2f;font-weight:700;">{escape(a['forecast'])}</td>
        </tr>"""

    sections = ""
    if rainfall_alerts:
        sections += f"""
        <h2 style="margin:16px 0 8px;font-size:16px;color:#c62828;">&#9748; &#23454;&#26102;&#38477;&#38632;&#26816;&#27979;</h2>
        <p style="margin:0 0 8px;font-size:13px;color:#888;">&#26102;&#38388;&#65306;{escape(str(rainfall_ts))}</p>
        <table style="width:100%;border-collapse:collapse;">
            <thead><tr style="background:#fff3e0;">
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">&#22320;&#28857;</th>
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">&#30417;&#27979;&#31449;</th>
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">&#38632;&#37327; (5min)</th>
            </tr></thead>
            <tbody>{rainfall_rows}</tbody>
        </table>"""

    if forecast_alerts:
        period_str = f"{valid_period['start']} ~ {valid_period['end']}"
        sections += f"""
        <h2 style="margin:16px 0 8px;font-size:16px;color:#1565c0;">&#127783;&#65039; 2&#23567;&#26102;&#22825;&#27668;&#39044;&#25253;</h2>
        <p style="margin:0 0 8px;font-size:13px;color:#888;">&#39044;&#25253;&#26102;&#27573;&#65306;{escape(period_str)}</p>
        <table style="width:100%;border-collapse:collapse;">
            <thead><tr style="background:#e3f2fd;">
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">&#22320;&#28857;</th>
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">API &#21306;&#22495;</th>
                <th style="padding:8px 14px;text-align:left;font-size:12px;color:#666;">&#22825;&#27668;</th>
            </tr></thead>
            <tbody>{forecast_rows}</tbody>
        </table>"""

    return f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:540px;margin:0 auto;color:#333;">
        <div style="background:linear-gradient(135deg,#d32f2f,#ff7043);padding:22px;border-radius:12px 12px 0 0;text-align:center;">
            <h1 style="margin:0;color:#fff;font-size:22px;">&#127783;&#65039; &#26032;&#21152;&#22369;&#19979;&#38632;&#35686;&#25253;</h1>
            <p style="margin:6px 0 0;color:rgba(255,255,255,0.9);font-size:13px;">{now_sgt}</p>
        </div>
        <div style="background:#fff;padding:18px;border:1px solid #e0e0e0;border-top:none;">
            {sections}
        </div>
        <div style="background:#f9f9f9;padding:12px 18px;border:1px solid #e0e0e0;border-top:none;border-radius:0 0 12px 12px;">
            <p style="margin:0;font-size:11px;color:#999;text-align:center;">
                GitHub Actions &#33258;&#21160;&#21457;&#36865; &middot; &#27599;5&#20998;&#38047;&#26816;&#26597; &middot; 30&#20998;&#38047;&#20919;&#21364;&#38450;&#21047;
                <br>&#25968;&#25454;&#26469;&#28304;&#65306;data.gov.sg (NEA)
            </p>
        </div>
    </div>"""


def send_email(rainfall_alerts, forecast_alerts, rainfall_ts, valid_period):
    smtp_server = os.environ["SMTP_SERVER"]
    smtp_port = int(os.environ["SMTP_PORT"])
    smtp_user = os.environ["SMTP_USER"]
    smtp_pass = os.environ["SMTP_PASS"]
    recipient = os.getenv("TO_EMAIL", "").strip() or smtp_user
    if not all("@" in addr and not any(c in addr for c in "\r\n,; ") for addr in (smtp_user, recipient)):
        raise ValueError("Configure SMTP_USER and TO_EMAIL as single email addresses")

    html = build_html(rainfall_alerts, forecast_alerts, rainfall_ts, valid_period)

    msg = MIMEMultipart("alternative")
    now_str = datetime.now(SGT).strftime("%H:%M")
    msg["Subject"] = f"\U0001f327️ 新加坡下雨警报 - {now_str}"
    msg["From"] = smtp_user
    msg["To"] = recipient

    plain_parts = []
    if rainfall_alerts:
        plain_parts.append("实时降雨检测:")
        for a in rainfall_alerts:
            plain_parts.append(f"  - {a['location']} ({a['station_name']}): {a['rainfall_mm']}mm")
    if forecast_alerts:
        plain_parts.append("2小时天气预报:")
        for a in forecast_alerts:
            plain_parts.append(f"  - {a['location']} ({a['area']}): {a['forecast']}")
    plain = "\n".join(plain_parts)

    msg.attach(MIMEText(plain, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    transport = smtplib.SMTP_SSL if smtp_port == 465 else smtplib.SMTP
    context = ssl.create_default_context()
    options = {"context": context} if smtp_port == 465 else {}
    try:
        with transport(smtp_server, smtp_port, timeout=SMTP_TIMEOUT_SECONDS, **options) as server:
            if smtp_port != 465:
                server.starttls(context=context)
            server.login(smtp_user, smtp_pass)
            server.sendmail(smtp_user, [recipient], msg.as_string())
    except OSError as exc:
        # SMTP exceptions may contain addresses or a copy of the message.
        raise RuntimeError(f"Mail delivery failed ({type(exc).__name__})") from None


def main():
    now = datetime.now(SGT).strftime("%Y-%m-%d %H:%M:%S SGT")
    print(f"[{now}] Singapore Rain Alert v2.0")
    print("=" * 50)

    print("\n[1/2] Checking real-time rainfall (5-min stations)...")
    source_errors = []
    try:
        rainfall_alerts, rainfall_all, rainfall_ts = check_realtime_rainfall()
        for s in rainfall_all:
            marker = f"\U0001f327️ {s['rainfall_mm']}mm" if s['rainfall_mm'] > 0 else "✅ 0mm"
            print(f"  {s['location']} ({s['station_name']}): {marker}")
    except Exception as exc:
        rainfall_alerts = []
        rainfall_ts = "Unavailable"
        source_errors.append(f"real-time rainfall: {exc}")
        print(f"::warning title=Rainfall source unavailable::{exc}")

    print(f"\n[2/2] Checking 2-hour weather forecast...")
    try:
        forecast_alerts, forecast_all, valid_period = check_forecast()
        print(f"  Valid: {valid_period['start']} ~ {valid_period['end']}")
        for f in forecast_all:
            marker = "\U0001f327️ RAIN" if f in forecast_alerts else "✅ OK"
            print(f"  {f['location']} ({f['area']}): {f['forecast']}  [{marker}]")
    except Exception as exc:
        forecast_alerts = []
        valid_period = {"start": "Unavailable", "end": "Unavailable"}
        source_errors.append(f"2-hour forecast: {exc}")
        print(f"::warning title=Forecast source unavailable::{exc}")

    if len(source_errors) == 2:
        raise RuntimeError("Both weather sources failed: " + " | ".join(source_errors))

    has_rain = bool(rainfall_alerts or forecast_alerts)

    if not has_rain:
        print("\n✅ No rain in available observations or forecasts. No email sent.")
        return

    state = load_state()
    if is_in_cooldown(state):
        remaining = COOLDOWN_MINUTES - (time.time() - state["last_email_ts"]) / 60
        print(f"\n⚠️ Rain detected but in cooldown ({remaining:.0f} min remaining). Skipping email.")
        return

    trigger = []
    if rainfall_alerts:
        trigger.append("real-time rainfall")
    if forecast_alerts:
        trigger.append("2h forecast")
    print(f"\n\U0001f4e7 Rain detected via {' + '.join(trigger)}! Sending email...")

    send_email(rainfall_alerts, forecast_alerts, rainfall_ts, valid_period)
    state["last_email_ts"] = time.time()
    save_state(state)
    print("Alert sent.")


if __name__ == "__main__":
    main()

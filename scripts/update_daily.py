import json
import os
import re
import sys
import time
from datetime import date
import pandas as pd
import requests

PARQUET_PATH = "data/rolling_55d.parquet"
SUMMARY_PATH = "data/daily_summary.csv"
LATEST_JSON_PATH = "data/latest_stocks.json"
STREAMLIT_URL = "https://tw-stock-55d.streamlit.app/"
WINDOW_DAYS = 55
KEEP_DAYS = 60  # 保留最近 60 個交易日

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}
COMMON_STOCK_PATTERN = re.compile(r"^[1-9]\d{3}$")


def clean_float(val):
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if s in ("", "--", "---", "X", "除權", "除息"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def clean_int(val):
    f = clean_float(val)
    return int(f) if f is not None else 0


def fetch_twse_day(target_date: date) -> list[dict]:
    date_str = target_date.strftime("%Y%m%d")
    url = (
        f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
        f"?date={date_str}&type=ALLBUT0999&response=json"
    )
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"[TWSE] {date_str} 請求失敗: {e}")
        return []

    if data.get("stat") != "OK" or "tables" not in data:
        return []

    target_table = None
    for table in data["tables"]:
        fields = table.get("fields", [])
        if "證券代號" in fields and "收盤價" in fields and "最高價" in fields:
            target_table = table
            break
    if not target_table:
        return []

    fields = target_table["fields"]
    idx_code = fields.index("證券代號")
    idx_name = fields.index("證券名稱")
    idx_vol = fields.index("成交股數")
    idx_open = fields.index("開盤價")
    idx_high = fields.index("最高價")
    idx_low = fields.index("最低價")
    idx_close = fields.index("收盤價")

    rows = []
    iso_date = target_date.isoformat()
    for r in target_table.get("data", []):
        code = str(r[idx_code]).strip()
        if not COMMON_STOCK_PATTERN.match(code):
            continue
        close_p, high_p, low_p = clean_float(r[idx_close]), clean_float(r[idx_high]), clean_float(r[idx_low])
        if None in (close_p, high_p, low_p):
            continue
        rows.append({
            "date": iso_date, "market": "TWSE", "code": code,
            "name": str(r[idx_name]).strip(),
            "open": clean_float(r[idx_open]) or close_p,
            "high": high_p, "low": low_p, "close": close_p,
            "volume": clean_int(r[idx_vol]),
        })
    return rows


def fetch_tpex_day(target_date: date) -> list[dict]:
    date_str = target_date.strftime("%Y/%m/%d")
    url = (
        f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
        f"?date={date_str}&response=json"
    )
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print(f"[TPEx] {date_str} 請求失敗: {e}")
        return []

    tables = data.get("tables", [])
    if not tables or not tables[0].get("data"):
        return []

    rows = []
    iso_date = target_date.isoformat()
    for r in tables[0]["data"]:
        if len(r) < 9:
            continue
        code = str(r[0]).strip()
        if not COMMON_STOCK_PATTERN.match(code):
            continue
        close_p, high_p, low_p = clean_float(r[2]), clean_float(r[5]), clean_float(r[6])
        if None in (close_p, high_p, low_p):
            continue
        rows.append({
            "date": iso_date, "market": "TPEx", "code": code,
            "name": str(r[1]).strip(),
            "open": clean_float(r[4]) or close_p,
            "high": high_p, "low": low_p, "close": close_p,
            "volume": clean_int(r[8]),
        })
    return rows


def send_telegram(message: str):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("未設定 Telegram Secrets，略過推播。")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(url, json={"chat_id": chat_id, "text": message, "parse_mode": "Markdown"}, timeout=15)
    resp.raise_for_status()
    print("Telegram 推播發送成功！")


def main():
    if not os.path.exists(PARQUET_PATH):
        raise FileNotFoundError(f"找不到 {PARQUET_PATH}，請先執行 scripts/init_history.py")

    df = pd.read_parquet(PARQUET_PATH)
    today = date.today()
    today_iso = today.isoformat()

    # 嘗試抓取今日資料（若今日尚未存入）
    if today_iso not in df["date"].unique():
        twse_rows = fetch_twse_day(today)
        if twse_rows:
            time.sleep(1.5)
            tpex_rows = fetch_tpex_day(today)
            new_df = pd.DataFrame(twse_rows + tpex_rows)
            df = pd.concat([df, new_df], ignore_index=True)
            recent_dates = sorted(df["date"].unique())[-KEEP_DAYS:]
            df = df[df["date"].isin(recent_dates)].sort_values(["date", "code"]).reset_index(drop=True)
            df.to_parquet(PARQUET_PATH, index=False)
            print(f"已更新 {today_iso} 行情（共 {len(new_df)} 檔）。")
        else:
            if os.path.exists(SUMMARY_PATH):
                print(f"{today_iso} 為休市日或尚未公布盤後資料，改以現有最新交易日重新計算交集。")

    # 取得最新交易日並取近 55 個交易日計算
    all_dates = sorted(df["date"].unique())
    latest_date = all_dates[-1]
    window_dates = all_dates[-WINDOW_DAYS:]
    w_df = df[df["date"].isin(window_dates)]

    stats = w_df.groupby("code").agg(
        max_55=("high", "max"),
        min_55=("low", "min"),
        days_cnt=("date", "count"),
    ).reset_index()

    latest_df = w_df[w_df["date"] == latest_date].copy()
    if len(all_dates) >= 2:
        prev_date = all_dates[-2]
        prev_df = w_df[w_df["date"] == prev_date][["code", "close"]].rename(columns={"close": "prev_close"})
        latest_df = latest_df.merge(prev_df, on="code", how="left")
        latest_df["change_pct"] = ((latest_df["close"] - latest_df["prev_close"]) / latest_df["prev_close"] * 100).round(2)
    else:
        latest_df["change_pct"] = 0.0

    merged = latest_df.merge(stats, on="code", how="inner")
    valid = merged[merged["days_cnt"] >= 40].copy()

    # 計算當日估算成交值（億元）與全市場成交值排名
    valid["turnover"] = valid["close"] * valid["volume"]
    valid["turnover_yi"] = (valid["turnover"] / 1e8).round(2)
    valid["turnover_rank"] = valid["turnover"].rank(ascending=False, method="min").astype(int)

    # 全部 55 日新高／新低（依成交值由大到小排序）
    high_df = valid[valid["high"] >= valid["max_55"]].sort_values("turnover_rank")
    low_df = valid[valid["low"] <= valid["min_55"]].sort_values("turnover_rank")

    # 建議追蹤標的：與當日成交值前 100 名取交集
    focus_high_df = high_df[high_df["turnover_rank"] <= 100].copy()
    focus_low_df = low_df[low_df["turnover_rank"] <= 100].copy()

    total_cnt = len(valid)
    high_cnt = len(high_df)
    low_cnt = len(low_df)
    high_pct = round(high_cnt / total_cnt * 100, 2) if total_cnt else 0.0
    low_pct = round(low_cnt / total_cnt * 100, 2) if total_cnt else 0.0

    # 更新 daily_summary.csv
    new_summary = pd.DataFrame([{
        "date": latest_date,
        "total_stocks": total_cnt,
        "high_55_count": high_cnt,
        "high_55_pct": high_pct,
        "low_55_count": low_cnt,
        "low_55_pct": low_pct,
        "net_high_count": high_cnt - low_cnt,
    }])

    if os.path.exists(SUMMARY_PATH):
        old_summary = pd.read_csv(SUMMARY_PATH)
        old_summary = old_summary[old_summary["date"] != latest_date]
        summary_df = pd.concat([old_summary, new_summary], ignore_index=True).sort_values("date")
    else:
        summary_df = new_summary

    summary_df.to_csv(SUMMARY_PATH, index=False)

    # 寫入當日個股明細與交集清單 JSON
    cols = ["turnover_rank", "code", "name", "market", "close", "change_pct", "turnover_yi", "volume"]
    latest_payload = {
        "date": latest_date,
        "focus_high": focus_high_df[cols].fillna(0).to_dict(orient="records"),
        "focus_low": focus_low_df[cols].fillna(0).to_dict(orient="records"),
        "high_stocks": high_df[cols].fillna(0).to_dict(orient="records"),
        "low_stocks": low_df[cols].fillna(0).to_dict(orient="records"),
    }
    with open(LATEST_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(latest_payload, f, ensure_ascii=False, indent=2)

    print(
        f"[{latest_date}] 完成：新高 {high_cnt} 家（前100大交集 {len(focus_high_df)} 家） / "
        f"新低 {low_cnt} 家（前100大交集 {len(focus_low_df)} 家）"
    )

    # 組裝 Telegram 推播（列出前 8 檔交集標的）
    def format_focus_list(df_sub, limit=8):
        if df_sub.empty:
            return "無"
        items = [
            f"{r['name']}({r['code']}) {r['change_pct']:+.1f}% / {r['turnover_yi']}億"
            for _, r in df_sub.head(limit).iterrows()
        ]
        suffix = f" ...等共 {len(df_sub)} 檔" if len(df_sub) > limit else ""
        return "\n".join(f"• {x}" for x in items) + suffix

    msg = (
        f"📊 *台股 55 日新高／新低日報（{latest_date}）*\n\n"
        f"🔥 創 55 日新高：*{high_cnt} 家*（{high_pct}%）\n"
        f"❄️ 跌 55 日新低：*{low_cnt} 家*（{low_pct}%）\n"
        f"📈 淨創高家數：*{high_cnt - low_cnt:+d} 家*\n\n"
        f"⭐ *強勢追蹤（新高 ∩ 成交值前100）*\n{format_focus_list(focus_high_df)}\n\n"
        f"⚠️ *弱勢追蹤（新低 ∩ 成交值前100）*\n{format_focus_list(focus_low_df)}\n\n"
        f"🔗 完整儀表板：{STREAMLIT_URL}"
    )
    send_telegram(msg)


if __name__ == "__main__":
    main()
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
KEEP_DAYS = 60

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}
COMMON_STOCK_PATTERN = re.compile(r"^[1-9]\d{3}$")

# 證交所與櫃買中心官方產業別代碼對照表
INDUSTRY_MAP = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維",
    "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業",
    "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "13": "電子工業",
    "14": "建材營造", "15": "航運業", "16": "觀光餐旅", "17": "金融保險",
    "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學工業",
    "22": "生技醫療業", "23": "油電燃氣業", "24": "半導體業", "25": "電腦及週邊設備業",
    "26": "光電業", "27": "通信網路業", "28": "電子零組件業", "29": "電子通路業",
    "30": "資訊服務業", "31": "其他電子業", "32": "文化創意業", "33": "農業科技業",
    "34": "電子商務", "35": "綠能環保", "36": "數位雲端", "37": "運動休閒",
    "38": "居家生活", "80": "管理股票",
}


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


def fetch_industry_map() -> dict[str, str]:
    """從證交所與櫃買中心 OpenAPI 取得個股產業別對照表"""
    code_to_ind = {}

    # 1. 上市公司基本資料 (TWSE OpenAPI，中文欄名)
    try:
        resp = requests.get(
            "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
            headers=HEADERS, timeout=20
        )
        resp.raise_for_status()
        for item in resp.json():
            code = str(item.get("公司代號", "")).strip()
            ind_code = str(item.get("產業別", "")).strip().zfill(2)
            if code:
                code_to_ind[code] = INDUSTRY_MAP.get(ind_code, "其他")
    except Exception as e:
        print(f"[TWSE 產業別] 取得失敗: {e}")

    # 2. 上櫃公司基本資料 (TPEx OpenAPI，英文欄名)
    try:
        resp = requests.get(
            "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
            headers=HEADERS, timeout=20
        )
        resp.raise_for_status()
        for item in resp.json():
            code = str(item.get("SecuritiesCompanyCode", item.get("公司代號", ""))).strip()
            raw_ind = str(item.get("Industry", item.get("產業別", ""))).strip()
            ind_code = raw_ind.zfill(2) if raw_ind.isdigit() else raw_ind
            if code:
                code_to_ind[code] = INDUSTRY_MAP.get(ind_code, raw_ind or "其他")
    except Exception as e:
        print(f"[TPEx 產業別] 取得失敗: {e}")

    print(f"已載入產業別對照表（共 {len(code_to_ind)} 檔）。")
    return code_to_ind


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

    # 檢查今日在資料庫裡是否已有「完整資料」（至少 1,500 檔）
    today_existing_cnt = len(df[df["date"] == today_iso])
    need_fetch = (today_iso not in df["date"].unique()) or (today_existing_cnt < 1500)

    # 若今日已有完整資料，直接結束，避免多重備援時段重複執行與推播
    if not need_fetch:
        print(f"{today_iso} 已有完整資料（{today_existing_cnt} 檔），略過重複執行與推播。")
        sys.exit(0)

    if today_existing_cnt > 0:
        print(f"偵測到 {today_iso} 僅有 {today_existing_cnt} 檔（不完整），準備重新抓取...")

    twse_rows, tpex_rows = [], []
    # 最多重試 3 次，避免單次連線逾時
    for attempt in range(1, 4):
        if not twse_rows:
            twse_rows = fetch_twse_day(today)
        if not tpex_rows:
            time.sleep(2)
            tpex_rows = fetch_tpex_day(today)
        if twse_rows and tpex_rows:
            break
        print(f"第 {attempt} 次抓取不完整（TWSE: {len(twse_rows)}, TPEx: {len(tpex_rows)}），等待後重試...")
        time.sleep(3)

    # 防呆檢查：上市與上櫃都必須抓到資料，且總數需達標
    if len(twse_rows) >= 800 and len(tpex_rows) >= 600:
        # 先移除今日舊的（可能不完整的）資料，再寫入完整新資料
        df = df[df["date"] != today_iso]
        new_df = pd.DataFrame(twse_rows + tpex_rows)
        df = pd.concat([df, new_df], ignore_index=True)
        recent_dates = sorted(df["date"].unique())[-KEEP_DAYS:]
        df = df[df["date"].isin(recent_dates)].sort_values(["date", "code"]).reset_index(drop=True)
        df.to_parquet(PARQUET_PATH, index=False)
        print(f"已完整更新 {today_iso} 行情（TWSE: {len(twse_rows)}, TPEx: {len(tpex_rows)}, 合計 {len(new_df)} 檔）。")
    elif len(twse_rows) == 0 and len(tpex_rows) == 0:
        if os.path.exists(SUMMARY_PATH):
            print(f"{today_iso} 為休市日或尚未公布盤後資料，結束執行。")
            sys.exit(0)
    else:
        print(f"❌ 資料不完整（TWSE: {len(twse_rows)}, TPEx: {len(tpex_rows)}），已略過寫入避免污染資料庫！")
        sys.exit(1)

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

    # 貼上官方產業別
    industry_map = fetch_industry_map()
    valid["industry"] = valid["code"].map(industry_map).fillna("未分類")

    # 計算當日估算成交值（億元）與全市場成交值排名
    valid["turnover"] = valid["close"] * valid["volume"]
    valid["turnover_yi"] = (valid["turnover"] / 1e8).round(2)
    valid["turnover_rank"] = valid["turnover"].rank(ascending=False, method="min").astype(int)

    high_df = valid[valid["high"] >= valid["max_55"]].sort_values("turnover_rank")
    low_df = valid[valid["low"] <= valid["min_55"]].sort_values("turnover_rank")

    focus_high_df = high_df[high_df["turnover_rank"] <= 100].copy()
    focus_low_df = low_df[low_df["turnover_rank"] <= 100].copy()

    total_cnt = len(valid)
    high_cnt = len(high_df)
    low_cnt = len(low_df)
    high_pct = round(high_cnt / total_cnt * 100, 2) if total_cnt else 0.0
    low_pct = round(low_cnt / total_cnt * 100, 2) if total_cnt else 0.0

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

    cols = ["turnover_rank", "code", "name", "industry", "market", "close", "change_pct", "turnover_yi", "volume"]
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

    def format_focus_list(df_sub, limit=8):
        if df_sub.empty:
            return "無"
        items = [
            f"[{r['industry']}] {r['name']}({r['code']}) {r['change_pct']:+.1f}% / {r['turnover_yi']}億"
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

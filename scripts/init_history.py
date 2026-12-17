import os
import re
import time
from datetime import date, timedelta
import requests
import pandas as pd

# 目標收集的交易日天數（多抓 5 天緩衝，確保滾動計算 55 日高低點時資料充足）
TARGET_TRADING_DAYS = 60
OUTPUT_PATH = "data/rolling_55d.parquet"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

# 只保留四位數一般普通股（排除 00 開頭 ETF、權證、特別股等）
COMMON_STOCK_PATTERN = re.compile(r"^[1-9]\d{3}$")


def clean_float(val):
    """將含逗號或無效字元的價格字串轉為 float"""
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
    """將成交股數字串轉為 int"""
    f = clean_float(val)
    return int(f) if f is not None else 0


def fetch_twse_day(target_date: date) -> list[dict]:
    """抓取證交所（上市）單日收盤行情"""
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
        print(f"  [TWSE] {date_str} 請求失敗: {e}")
        return []

    if data.get("stat") != "OK" or "tables" not in data:
        return []

    # 尋找包含「每日收盤行情」的表格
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

        close_p = clean_float(r[idx_close])
        high_p = clean_float(r[idx_high])
        low_p = clean_float(r[idx_low])
        if close_p is None or high_p is None or low_p is None:
            continue

        rows.append({
            "date": iso_date,
            "market": "TWSE",
            "code": code,
            "name": str(r[idx_name]).strip(),
            "open": clean_float(r[idx_open]) or close_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": clean_int(r[idx_vol]),
        })
    return rows


def fetch_tpex_day(target_date: date) -> list[dict]:
    """抓取櫃買中心（上櫃）單日收盤行情"""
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
        print(f"  [TPEx] {date_str} 請求失敗: {e}")
        return []

    tables = data.get("tables", [])
    if not tables or not tables[0].get("data"):
        return []

    # 櫃買中心欄位順序：0:代號, 1:名稱, 2:收盤, 3:漲跌, 4:開盤, 5:最高, 6:最低, 8:成交股數
    rows = []
    iso_date = target_date.isoformat()
    for r in tables[0]["data"]:
        if len(r) < 9:
            continue
        code = str(r[0]).strip()
        if not COMMON_STOCK_PATTERN.match(code):
            continue

        close_p = clean_float(r[2])
        high_p = clean_float(r[5])
        low_p = clean_float(r[6])
        if close_p is None or high_p is None or low_p is None:
            continue

        rows.append({
            "date": iso_date,
            "market": "TPEx",
            "code": code,
            "name": str(r[1]).strip(),
            "open": clean_float(r[4]) or close_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": clean_int(r[8]),
        })
    return rows


def main():
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)

    all_rows = []
    collected_days = 0
    curr_date = date.today()
    max_lookback = 120  # 最多往回找 120 個日曆天，避免無窮迴圈

    print(f"開始抓取過去 {TARGET_TRADING_DAYS} 個交易日的上市櫃收盤行情...")

    for _ in range(max_lookback):
        if collected_days >= TARGET_TRADING_DAYS:
            break

        # 跳過週六、週日
        if curr_date.weekday() >= 5:
            curr_date -= timedelta(days=1)
            continue

        twse_rows = fetch_twse_day(curr_date)
        if not twse_rows:
            print(f"[{curr_date}] 休市或尚未公布盤後資料，略過。")
            curr_date -= timedelta(days=1)
            time.sleep(1.5)
            continue

        time.sleep(1.5)
        tpex_rows = fetch_tpex_day(curr_date)

        day_total = len(twse_rows) + len(tpex_rows)
        all_rows.extend(twse_rows)
        all_rows.extend(tpex_rows)
        collected_days += 1

        print(
            f"[{curr_date}] 第 {collected_days:02d}/{TARGET_TRADING_DAYS} 個交易日完成 "
            f"(上市 {len(twse_rows)} 檔, 上櫃 {len(tpex_rows)} 檔, 合計 {day_total} 檔)"
        )

        curr_date -= timedelta(days=1)
        time.sleep(3.0)  # 禮貌性延遲，避免觸發官方限流

    if not all_rows:
        raise RuntimeError("未成功抓取任何資料，請檢查網路連線或官方 API 狀態。")

    df = pd.DataFrame(all_rows)
    df = df.sort_values(["date", "code"]).reset_index(drop=True)
    df.to_parquet(OUTPUT_PATH, index=False)

    print(f"\n初始化完成！共收集 {collected_days} 個交易日、{len(df):,} 筆資料。")
    print(f"檔案已儲存至：{OUTPUT_PATH}")


if __name__ == "__main__":
    main()
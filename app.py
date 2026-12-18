import json
import os
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

st.set_page_config(page_title="台股 55 日新高／新低市場廣度", page_icon="📊", layout="wide")

SUMMARY_PATH = "data/daily_summary.csv"
LATEST_JSON_PATH = "data/latest_stocks.json"


@st.cache_data(ttl=1800)
def load_data():
    summary_df = pd.read_csv(SUMMARY_PATH)
    summary_df = summary_df.sort_values("date").reset_index(drop=True)
    with open(LATEST_JSON_PATH, "r", encoding="utf-8") as f:
        latest_json = json.load(f)
    return summary_df, latest_json


st.title("📊 台股 55 日新高／新低市場廣度儀表板")

if not os.path.exists(SUMMARY_PATH) or not os.path.exists(LATEST_JSON_PATH):
    st.warning("尚未產生每日統計資料，請先執行一次 `python scripts/update_daily.py`。")
    st.stop()

summary_df, latest_json = load_data()
latest = summary_df.iloc[-1]
prev = summary_df.iloc[-2] if len(summary_df) >= 2 else None

st.caption(f"最新資料日期：**{latest['date']}** ｜ 有效統計普通股家數：{int(latest['total_stocks'])} 家（上市＋上櫃）")

# 1. 頂部 KPI 卡片
col1, col2, col3 = st.columns(3)
high_delta = int(latest["high_55_count"] - prev["high_55_count"]) if prev is not None else None
low_delta = int(latest["low_55_count"] - prev["low_55_count"]) if prev is not None else None
net_delta = int(latest["net_high_count"] - prev["net_high_count"]) if prev is not None else None

col1.metric(
    label=f"🔥 創 55 日新高 ({latest['high_55_pct']}%)",
    value=f"{int(latest['high_55_count'])} 家",
    delta=f"{high_delta:+d} 家" if high_delta is not None else None,
)
col2.metric(
    label=f"❄️ 跌破 55 日新低 ({latest['low_55_pct']}%)",
    value=f"{int(latest['low_55_count'])} 家",
    delta=f"{low_delta:+d} 家" if low_delta is not None else None,
    delta_color="inverse",
)
col3.metric(
    label="📈 淨創高家數 (新高 - 新低)",
    value=f"{int(latest['net_high_count']):+d} 家",
    delta=f"{net_delta:+d} 家" if net_delta is not None else None,
)

st.divider()

# 2. 每日 55 日新高／新低增減變化趨勢圖
st.subheader("📈 每日 55 日新高／新低家數變化趨勢")

tab_line, tab_net = st.tabs(["新高 vs. 新低家數趨勢", "淨創高家數 (多空力道)"])

with tab_line:
    fig_line = go.Figure()
    fig_line.add_trace(go.Scatter(
        x=summary_df["date"],
        y=summary_df["high_55_count"],
        mode="lines+markers",
        name="創 55 日新高家數",
        line=dict(color="#EF553B", width=3),
        hovertemplate="日期: %{x}<br>創 55 日新高: %{y} 家<extra></extra>",
    ))
    fig_line.add_trace(go.Scatter(
        x=summary_df["date"],
        y=summary_df["low_55_count"],
        mode="lines+markers",
        name="跌 55 日新低家數",
        line=dict(color="#00CC96", width=3),
        hovertemplate="日期: %{x}<br>跌 55 日新低: %{y} 家<extra></extra>",
    ))
    fig_line.update_layout(
        xaxis_title="交易日期",
        yaxis_title="家數",
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=20, r=20, t=40, b=20),
    )
    st.plotly_chart(fig_line, use_container_width=True)

with tab_net:
    colors = ["#EF553B" if v >= 0 else "#00CC96" for v in summary_df["net_high_count"]]
    fig_net = go.Figure(go.Bar(
        x=summary_df["date"],
        y=summary_df["net_high_count"],
        marker_color=colors,
        name="淨創高家數",
        hovertemplate="日期: %{x}<br>淨創高: %{y:+d} 家<extra></extra>",
    ))
    fig_net.update_layout(
        xaxis_title="交易日期",
        yaxis_title="淨家數 (新高 - 新低)",
        hovermode="x unified",
        margin=dict(l=20, r=20, t=20, b=20),
    )
    st.plotly_chart(fig_net, use_container_width=True)

st.divider()

# 3. 建議追蹤標的與當日個股明細表
st.subheader(f"⭐ {latest_json['date']} 建議追蹤標的與個股明細")

focus_high = latest_json.get("focus_high", [])
focus_low = latest_json.get("focus_low", [])
all_high = latest_json.get("high_stocks", [])
all_low = latest_json.get("low_stocks", [])

# 收集今日所有出現過的產業別供篩選
all_industries = sorted({
    s.get("industry", "未分類")
    for s in (all_high + all_low)
    if s.get("industry")
})

f_col1, f_col2 = st.columns([1, 2])
with f_col1:
    keyword = st.text_input("🔍 搜尋股票代號或名稱", placeholder="例如：2330 或 台積電")
with f_col2:
    selected_industries = st.multiselect(
        "🏭 依產業別篩選（可複選，留空顯示全部）",
        options=all_industries,
        default=[],
    )

tab_fh, tab_fl, tab_h, tab_l = st.tabs([
    f"⭐ 強勢追蹤：新高 ∩ 前100大 ({len(focus_high)} 家)",
    f"⚠️ 弱勢追蹤：新低 ∩ 前100大 ({len(focus_low)} 家)",
    f"🔥 全部 55 日新高 ({len(all_high)} 家)",
    f"❄️ 全部 55 日新低 ({len(all_low)} 家)",
])


def render_stock_table(stock_list):
    if not stock_list:
        st.info("今日無符合條件之個股。")
        return
    tdf = pd.DataFrame(stock_list)
    if keyword:
        tdf = tdf[tdf["code"].str.contains(keyword) | tdf["name"].str.contains(keyword)]
    if selected_industries and "industry" in tdf.columns:
        tdf = tdf[tdf["industry"].isin(selected_industries)]
    if tdf.empty:
        st.info("篩選條件下無符合個股。")
        return
    rename_map = {
        "turnover_rank": "成交值排名",
        "code": "代號",
        "name": "名稱",
        "industry": "產業別",
        "market": "市場",
        "close": "收盤價",
        "change_pct": "漲跌幅(%)",
        "turnover_yi": "成交額(億)",
        "volume": "成交股數",
    }
    tdf = tdf.rename(columns={k: v for k, v in rename_map.items() if k in tdf.columns})
    st.dataframe(tdf, use_container_width=True, hide_index=True)


with tab_fh:
    render_stock_table(focus_high)

with tab_fl:
    render_stock_table(focus_low)

with tab_h:
    render_stock_table(all_high)

with tab_l:
    render_stock_table(all_low)
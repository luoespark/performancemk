"""
Meta / TikTok 광고 성과 분석 스크립트
=====================================
사용법:
  python3 analyze_ads.py             → Meta API에서 자동으로 데이터 가져옴 (오늘)
  python3 analyze_ads.py 7           → 최근 7일 데이터
  python3 analyze_ads.py 2026-04-01 2026-04-06  → 기간 지정
  python3 analyze_ads.py --csv       → data/ 폴더의 CSV 파일 사용 (수동 모드)

필요 패키지: pandas, matplotlib, jinja2, requests
"""

import os
import sys
import glob
import json
from datetime import datetime, timedelta

import pandas as pd
import requests
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker

# ─── 설정값 ───────────────────────────────────────────────
TARGET_ROAS = 2.0
TARGET_CPA = 15000
ANOMALY_CPA_THRESHOLD = 0.3   # 전일 대비 30% 이상 급등
ANOMALY_CTR_THRESHOLD = 0.5   # 전일 대비 50% 이상 급락

DATA_DIR = "data"              # CSV 파일을 넣는 폴더
GRAPH_API_VERSION = "v25.0"
# ──────────────────────────────────────────────────────────

plt.rcParams["font.family"] = "AppleGothic"
plt.rcParams["axes.unicode_minus"] = False


# ═══════════════════════════════════════════════════════════
# 0. Meta API 데이터 수집
# ═══════════════════════════════════════════════════════════

def load_env():
    """프로젝트 루트의 .env 파일에서 설정 읽기"""
    env = {}
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return env
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def fetch_meta_api(date_start, date_end):
    """Meta Marketing API에서 캠페인별 일별 성과 데이터 가져오기"""
    env = load_env()
    token = env.get("META_ACCESS_TOKEN")
    account_id = env.get("META_AD_ACCOUNT_ID")

    if not token or not account_id:
        print("❌ .env 파일에 META_ACCESS_TOKEN, META_AD_ACCOUNT_ID가 필요합니다.")
        sys.exit(1)

    print(f"  📡 Meta API 호출 중... ({date_start} ~ {date_end})")

    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{account_id}/insights"
    params = {
        "access_token": token,
        "level": "campaign",
        "time_range": json.dumps({"since": date_start, "until": date_end}),
        "time_increment": 1,  # 일별
        "fields": ",".join([
            "campaign_name",
            "impressions",
            "clicks",
            "spend",
            "ctr",
            "cpm",
            "actions",
            "action_values",
            "cost_per_action_type",
        ]),
        "limit": 500,
    }

    all_rows = []
    while url:
        resp = requests.get(url, params=params)
        if resp.status_code != 200:
            error_msg = resp.json().get("error", {}).get("message", resp.text)
            print(f"❌ API 오류: {error_msg}")
            sys.exit(1)

        result = resp.json()
        for row in result.get("data", []):
            # actions에서 구매(purchase) 전환수 추출
            conversions = 0
            revenue = 0
            cart_adds = 0

            for action in row.get("actions", []):
                if action["action_type"] == "offsite_conversion.fb_pixel_purchase":
                    conversions = int(action["value"])
                elif action["action_type"] == "offsite_conversion.fb_pixel_add_to_cart":
                    cart_adds = int(action["value"])

            for av in row.get("action_values", []):
                if av["action_type"] == "offsite_conversion.fb_pixel_purchase":
                    revenue = float(av["value"])

            spend = float(row.get("spend", 0))
            impressions = int(row.get("impressions", 0))
            clicks = int(row.get("clicks", 0))

            all_rows.append({
                "캠페인명": row.get("campaign_name", ""),
                "날짜": row.get("date_start", ""),
                "노출수": impressions,
                "클릭수": clicks,
                "비용": spend,
                "전환수": conversions,
                "전환매출": revenue,
                "장바구니": cart_adds,
                "CTR": float(row.get("ctr", 0)),
                "CPM": float(row.get("cpm", 0)),
            })

        # 다음 페이지
        paging = result.get("paging", {})
        url = paging.get("next")
        params = {}  # next URL에 이미 params 포함

    if not all_rows:
        print(f"  ℹ️  해당 기간({date_start} ~ {date_end})에 데이터가 없습니다.")
        sys.exit(0)

    df = pd.DataFrame(all_rows)
    df["날짜"] = pd.to_datetime(df["날짜"])

    # ROAS, CPA, CVR 계산
    df["ROAS"] = df["전환매출"] / df["비용"].replace(0, float("nan"))
    df["CPA"] = df["비용"] / df["전환수"].replace(0, float("nan"))
    df["CVR"] = (df["전환수"] / df["클릭수"].replace(0, float("nan"))) * 100

    # 비용 0인 행 제외
    active = df[df["비용"] > 0].copy()
    inactive_count = len(df) - len(active)
    if inactive_count > 0:
        print(f"  ℹ️  비용 0원인 비활성 캠페인 {inactive_count}개 제외")

    print(f"  ✓ API에서 활성 캠페인 {active['캠페인명'].nunique()}개, {len(active)}행 로드 완료")
    return active


# ═══════════════════════════════════════════════════════════
# 1. 데이터 로드 & 전처리 (CSV 모드)
# ═══════════════════════════════════════════════════════════

# Meta 광고관리자 컬럼 → 내부 컬럼 매핑
META_COLUMN_MAP = {
    "보고 시작": "날짜",
    "캠페인 이름": "캠페인명",
    "지출 금액 (KRW)": "비용",
    "CTR(링크 클릭률)": "CTR",
    "CPM(1,000회 노출당 비용) (KRW)": "CPM",
    "결과": "전환수",
    "구매 ROAS(광고 지출 대비 수익률)": "ROAS",
    "장바구니에 담기": "장바구니",
}


def load_data():
    """data/ 폴더의 모든 CSV를 읽어 하나로 합침"""
    if not os.path.isdir(DATA_DIR):
        os.makedirs(DATA_DIR, exist_ok=True)
        print(f"📁 '{DATA_DIR}/' 폴더를 생성했습니다.")
        print(f"   이 폴더에 Meta/TikTok CSV 파일을 넣고 다시 실행해주세요.")
        sys.exit(0)

    csv_files = glob.glob(os.path.join(DATA_DIR, "*.csv"))
    if not csv_files:
        print(f"❌ '{DATA_DIR}/' 폴더에 CSV 파일이 없습니다.")
        print(f"   Meta 광고관리자에서 다운받은 CSV를 넣어주세요.")
        sys.exit(1)

    frames = []
    for path in csv_files:
        print(f"  📄 {os.path.basename(path)} 로딩...")
        df = pd.read_csv(path, encoding="utf-8-sig")
        df["_파일명"] = os.path.basename(path)
        frames.append(df)

    data = pd.concat(frames, ignore_index=True)
    data = normalize_columns(data)
    return data


def normalize_columns(df):
    """Meta 광고관리자 컬럼명을 내부 컬럼명으로 변환하고 파생 지표 계산"""
    d = df.rename(columns=META_COLUMN_MAP)

    # 날짜
    if "날짜" in d.columns:
        d["날짜"] = pd.to_datetime(d["날짜"], errors="coerce")

    # 숫자 변환
    for col in ["비용", "CPM", "CTR", "전환수", "ROAS", "장바구니"]:
        if col in d.columns:
            d[col] = pd.to_numeric(d[col], errors="coerce").fillna(0)

    # 비용 0인 캠페인 제외 (비활성 캠페인)
    if "비용" in d.columns:
        active = d[d["비용"] > 0].copy()
        inactive_count = len(d) - len(active)
        if inactive_count > 0:
            print(f"  ℹ️  비용 0원인 비활성 캠페인 {inactive_count}개 제외")
        d = active

    # 파생 지표 계산
    if "비용" in d.columns and "CPM" in d.columns:
        # 노출수 = (비용 / CPM) * 1000
        d["노출수"] = (d["비용"] / d["CPM"].replace(0, float("nan")) * 1000).fillna(0).astype(int)

    if "노출수" in d.columns and "CTR" in d.columns:
        # 클릭수 = 노출수 * CTR / 100
        d["클릭수"] = (d["노출수"] * d["CTR"] / 100).fillna(0).astype(int)

    if "ROAS" in d.columns and "비용" in d.columns:
        # 전환매출 = ROAS * 비용
        d["전환매출"] = (d["ROAS"] * d["비용"]).fillna(0)

    if "전환수" in d.columns and "비용" in d.columns:
        # CPA = 비용 / 전환수
        d["CPA"] = d["비용"] / d["전환수"].replace(0, float("nan"))

    if "전환수" in d.columns and "클릭수" in d.columns:
        # CVR = 전환수 / 클릭수 * 100
        d["CVR"] = (d["전환수"] / d["클릭수"].replace(0, float("nan")) * 100)

    return d


# ═══════════════════════════════════════════════════════════
# 2. 분석 함수들
# ═══════════════════════════════════════════════════════════

def campaign_summary(data):
    """캠페인별 핵심 지표 요약"""
    cols_to_show = ["캠페인명"]
    metrics = {}

    for col in ["노출수", "클릭수", "비용", "전환수", "전환매출", "장바구니"]:
        if col in data.columns:
            metrics[col] = (col, "sum")
    for col in ["CTR", "ROAS"]:
        if col in data.columns:
            metrics[col] = (col, "mean")

    agg = data.groupby("캠페인명").agg(**metrics).reset_index()

    # CPA 재계산 (합계 기준)
    if "비용" in agg.columns and "전환수" in agg.columns:
        agg["CPA"] = agg["비용"] / agg["전환수"].replace(0, float("nan"))

    return agg


def action_recommendations(data):
    """액션 추천"""
    camp = campaign_summary(data)

    # 예산 증액 추천: ROAS >= 목표 AND CPA <= 목표
    budget_up = pd.DataFrame()
    if "ROAS" in camp.columns and "CPA" in camp.columns:
        budget_up = camp[
            (camp["ROAS"] >= TARGET_ROAS) & (camp["CPA"] <= TARGET_CPA)
        ]

    # 중단 추천: ROAS 1.0 미만
    stop_candidates = pd.DataFrame()
    if "ROAS" in camp.columns:
        stop_candidates = camp[camp["ROAS"] < 1.0]

    # 스케일업 가능: CTR 높은데 비용 적은 경우
    scaleup = pd.DataFrame()
    if "CTR" in camp.columns and "비용" in camp.columns and len(camp) >= 2:
        ctr_median = camp["CTR"].median()
        cost_median = camp["비용"].median()
        scaleup = camp[(camp["CTR"] >= ctr_median) & (camp["비용"] <= cost_median)]

    return budget_up, stop_candidates, scaleup


def detect_anomalies(data):
    """이상징후 탐지 (여러 날짜 데이터가 있을 때만 동작)"""
    if "날짜" not in data.columns:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    dates = data["날짜"].nunique()
    if dates < 2:
        # 하루치 데이터만 있으면 전일 비교 불가
        # 노출 정상 + 전환 0만 체크
        zero_conv = []
        if "노출수" in data.columns and "전환수" in data.columns:
            for _, r in data.iterrows():
                if r["노출수"] > 0 and r["전환수"] == 0:
                    zero_conv.append({
                        "캠페인명": r["캠페인명"],
                        "날짜": r["날짜"].strftime("%Y-%m-%d") if pd.notna(r["날짜"]) else "-",
                        "노출수": int(r["노출수"]),
                        "전환수": 0,
                    })
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(zero_conv) if zero_conv else pd.DataFrame()

    # 여러 날짜 데이터가 있을 때: 전일 대비 비교
    daily = data.groupby(["캠페인명", "날짜"]).agg(
        비용=("비용", "sum"), 전환수=("전환수", "sum"),
        노출수=("노출수", "sum"), 클릭수=("클릭수", "sum"),
        전환매출=("전환매출", "sum"),
    ).reset_index()
    daily["CPA"] = daily["비용"] / daily["전환수"].replace(0, float("nan"))
    daily["CTR"] = (daily["클릭수"] / daily["노출수"].replace(0, float("nan"))) * 100
    daily = daily.sort_values(["캠페인명", "날짜"])

    cpa_spike, ctr_drop, zero_conv = [], [], []

    for cn, grp in daily.groupby("캠페인명"):
        grp = grp.reset_index(drop=True)
        for i in range(1, len(grp)):
            prev, curr = grp.iloc[i - 1], grp.iloc[i]
            if pd.notna(prev["CPA"]) and prev["CPA"] > 0 and pd.notna(curr["CPA"]):
                change = (curr["CPA"] - prev["CPA"]) / prev["CPA"]
                if change >= ANOMALY_CPA_THRESHOLD:
                    cpa_spike.append({
                        "캠페인명": cn,
                        "날짜": curr["날짜"].strftime("%Y-%m-%d"),
                        "전일CPA": f"{prev['CPA']:,.0f}",
                        "당일CPA": f"{curr['CPA']:,.0f}",
                        "변동률": f"+{change:.0%}",
                    })
            if pd.notna(prev["CTR"]) and prev["CTR"] > 0 and pd.notna(curr["CTR"]):
                change = (prev["CTR"] - curr["CTR"]) / prev["CTR"]
                if change >= ANOMALY_CTR_THRESHOLD:
                    ctr_drop.append({
                        "캠페인명": cn,
                        "날짜": curr["날짜"].strftime("%Y-%m-%d"),
                        "전일CTR": f"{prev['CTR']:.2f}%",
                        "당일CTR": f"{curr['CTR']:.2f}%",
                        "변동률": f"-{change:.0%}",
                    })
        latest = grp.iloc[-1]
        if latest["노출수"] > 0 and latest["전환수"] == 0:
            zero_conv.append({
                "캠페인명": cn,
                "날짜": latest["날짜"].strftime("%Y-%m-%d"),
                "노출수": int(latest["노출수"]),
                "전환수": 0,
            })

    return (pd.DataFrame(cpa_spike) if cpa_spike else pd.DataFrame(),
            pd.DataFrame(ctr_drop) if ctr_drop else pd.DataFrame(),
            pd.DataFrame(zero_conv) if zero_conv else pd.DataFrame())


# ═══════════════════════════════════════════════════════════
# 3. 차트 생성
# ═══════════════════════════════════════════════════════════

def make_charts(data, camp_summary_df, chart_dir="charts"):
    os.makedirs(chart_dir, exist_ok=True)
    paths = {}

    # 캠페인별 ROAS 바 차트
    if "ROAS" in camp_summary_df.columns:
        plot_data = camp_summary_df.dropna(subset=["ROAS"]).sort_values("ROAS", ascending=True)
        if len(plot_data):
            fig, ax = plt.subplots(figsize=(10, max(3, len(plot_data) * 0.6)))
            colors = ["#4267B2" if r >= TARGET_ROAS else "#FF6B6B" for r in plot_data["ROAS"]]
            ax.barh(plot_data["캠페인명"], plot_data["ROAS"], color=colors, edgecolor="white")
            ax.axvline(x=TARGET_ROAS, color="red", linestyle="--", linewidth=1.5,
                       label=f"목표 ROAS ({TARGET_ROAS})")
            ax.set_xlabel("ROAS")
            ax.set_title("캠페인별 ROAS")
            ax.legend()
            plt.tight_layout()
            p = os.path.join(chart_dir, "campaign_roas.png")
            fig.savefig(p, dpi=120)
            plt.close(fig)
            paths["campaign_roas"] = p

    # 캠페인별 비용 vs 매출
    if "비용" in camp_summary_df.columns and "전환매출" in camp_summary_df.columns:
        plot_data = camp_summary_df.dropna(subset=["비용", "전환매출"])
        if len(plot_data):
            fig, ax = plt.subplots(figsize=(10, max(3, len(plot_data) * 0.6)))
            y_pos = range(len(plot_data))
            ax.barh([i - 0.15 for i in y_pos], plot_data["비용"], height=0.3,
                    color="#FF6B6B", label="비용", alpha=0.8)
            ax.barh([i + 0.15 for i in y_pos], plot_data["전환매출"], height=0.3,
                    color="#4ECDC4", label="매출", alpha=0.8)
            ax.set_yticks(list(y_pos))
            ax.set_yticklabels(plot_data["캠페인명"])
            ax.set_xlabel("금액 (원)")
            ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x/10000:,.0f}만"))
            ax.set_title("캠페인별 비용 vs 매출")
            ax.legend()
            plt.tight_layout()
            p = os.path.join(chart_dir, "cost_vs_revenue.png")
            fig.savefig(p, dpi=120)
            plt.close(fig)
            paths["cost_vs_revenue"] = p

    # 캠페인별 CPA
    if "CPA" in camp_summary_df.columns:
        plot_data = camp_summary_df.dropna(subset=["CPA"]).sort_values("CPA", ascending=True)
        if len(plot_data):
            fig, ax = plt.subplots(figsize=(10, max(3, len(plot_data) * 0.6)))
            colors = ["#4ECDC4" if c <= TARGET_CPA else "#FF6B6B" for c in plot_data["CPA"]]
            ax.barh(plot_data["캠페인명"], plot_data["CPA"], color=colors, edgecolor="white")
            ax.axvline(x=TARGET_CPA, color="red", linestyle="--", linewidth=1.5,
                       label=f"목표 CPA ({TARGET_CPA:,}원)")
            ax.set_xlabel("CPA (원)")
            ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x:,.0f}"))
            ax.set_title("캠페인별 CPA (전환당 비용)")
            ax.legend()
            plt.tight_layout()
            p = os.path.join(chart_dir, "campaign_cpa.png")
            fig.savefig(p, dpi=120)
            plt.close(fig)
            paths["campaign_cpa"] = p

    return paths


# ═══════════════════════════════════════════════════════════
# 4. 터미널 리포트
# ═══════════════════════════════════════════════════════════

def fmt(val, style="int"):
    if pd.isna(val):
        return "-"
    if style == "int":
        return f"{val:,.0f}"
    if style == "pct":
        return f"{val:.2f}%"
    if style == "float":
        return f"{val:.2f}"
    return str(val)


def print_terminal_report(data, camp_agg, budget_up, stop_df, scaleup,
                          cpa_spike, ctr_drop, zero_conv):
    W = 70
    SEP = "═" * W
    date_range = ""
    if "날짜" in data.columns:
        d_min = data["날짜"].min().strftime("%Y-%m-%d")
        d_max = data["날짜"].max().strftime("%Y-%m-%d")
        date_range = f"{d_min}" if d_min == d_max else f"{d_min} ~ {d_max}"

    print(f"\n{SEP}")
    print(f"  📊 광고 성과 리포트")
    print(f"  데이터 기간: {date_range}")
    print(f"  생성일시: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(SEP)

    # 전체 요약
    total_cost = data["비용"].sum() if "비용" in data.columns else 0
    total_conv = data["전환수"].sum() if "전환수" in data.columns else 0
    total_rev = data["전환매출"].sum() if "전환매출" in data.columns else 0
    total_roas = total_rev / total_cost if total_cost > 0 else 0
    total_cpa = total_cost / total_conv if total_conv > 0 else 0
    total_cart = data["장바구니"].sum() if "장바구니" in data.columns else 0

    print(f"\n▶ 전체 요약")
    print("-" * W)
    print(f"  총 지출:     {fmt(total_cost)}원")
    print(f"  총 전환매출: {fmt(total_rev)}원")
    print(f"  총 전환수:   {fmt(total_conv)}건")
    print(f"  총 ROAS:     {fmt(total_roas, 'float')}")
    print(f"  평균 CPA:    {fmt(total_cpa)}원")
    if total_cart > 0:
        print(f"  장바구니:    {fmt(total_cart)}건")

    # 캠페인별 성과
    print(f"\n▶ 캠페인별 성과")
    print("-" * W)
    camp_sorted = camp_agg.sort_values("비용", ascending=False) if "비용" in camp_agg.columns else camp_agg
    for _, r in camp_sorted.iterrows():
        roas_val = r.get("ROAS", float("nan"))
        flag = ""
        if pd.notna(roas_val):
            if roas_val >= TARGET_ROAS:
                flag = " ✅ 목표달성"
            elif roas_val < 1.0:
                flag = " 🔴 적자"
            else:
                flag = " ⚠️ 목표미달"

        print(f"\n  📌 {r['캠페인명']}{flag}")
        print(f"     비용: {fmt(r.get('비용'))}원", end="")
        print(f"  |  매출: {fmt(r.get('전환매출'))}원", end="")
        print(f"  |  ROAS: {fmt(r.get('ROAS'), 'float')}")
        print(f"     전환: {fmt(r.get('전환수'))}건", end="")
        print(f"  |  CPA: {fmt(r.get('CPA'))}원", end="")
        print(f"  |  CTR: {fmt(r.get('CTR'), 'pct')}")
        if "장바구니" in r.index and r["장바구니"] > 0:
            print(f"     장바구니: {fmt(r.get('장바구니'))}건")

    # 액션 추천
    print(f"\n▶ 액션 추천")
    print("-" * W)

    print(f"  💰 예산 증액 추천 (ROAS≥{TARGET_ROAS}, CPA≤{TARGET_CPA:,}원):")
    if len(budget_up):
        for _, r in budget_up.iterrows():
            print(f"     ✓ {r['캠페인명']} — ROAS {fmt(r.get('ROAS'), 'float')}, CPA {fmt(r.get('CPA'))}원")
    else:
        print("     해당 없음")

    print(f"\n  🛑 중단/점검 추천 (ROAS < 1.0):")
    if len(stop_df):
        for _, r in stop_df.iterrows():
            print(f"     ✗ {r['캠페인명']} — ROAS {fmt(r.get('ROAS'), 'float')}")
    else:
        print("     해당 없음")

    print(f"\n  🚀 스케일업 가능 (CTR↑ + 비용↓):")
    if len(scaleup):
        for _, r in scaleup.iterrows():
            print(f"     → {r['캠페인명']} — CTR {fmt(r.get('CTR'), 'pct')}, 비용 {fmt(r.get('비용'))}원")
    else:
        print("     해당 없음")

    # 이상징후
    print(f"\n▶ 이상징후 탐지")
    print("-" * W)

    if len(cpa_spike):
        print(f"  ⚠ CPA 급등 ({ANOMALY_CPA_THRESHOLD:.0%} 이상): {len(cpa_spike)}건")
        for _, r in cpa_spike.iterrows():
            print(f"     {r['캠페인명']} ({r['날짜']}) {r['전일CPA']}→{r['당일CPA']} ({r['변동률']})")
    if len(ctr_drop):
        print(f"  ⚠ CTR 급락 ({ANOMALY_CTR_THRESHOLD:.0%} 이상): {len(ctr_drop)}건")
        for _, r in ctr_drop.iterrows():
            print(f"     {r['캠페인명']} ({r['날짜']}) {r['전일CTR']}→{r['당일CTR']} ({r['변동률']})")
    if len(zero_conv):
        print(f"  ⚠ 노출 정상 + 전환 0: {len(zero_conv)}건")
        for _, r in zero_conv.iterrows():
            print(f"     {r['캠페인명']} ({r['날짜']}) 노출 {r['노출수']:,}")
    if not len(cpa_spike) and not len(ctr_drop) and not len(zero_conv):
        print("  이상징후 없음")

    if data["날짜"].nunique() < 2:
        print("\n  ℹ️  하루치 데이터만 있어 전일 대비 비교(CPA 급등/CTR 급락)는 불가합니다.")
        print("     여러 날짜의 CSV를 data/ 폴더에 넣으면 추이 분석이 가능합니다.")

    print(f"\n{SEP}\n")


# ═══════════════════════════════════════════════════════════
# 5. HTML 리포트
# ═══════════════════════════════════════════════════════════

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>광고 성과 리포트 — {{ date_range }}</title>
<style>
  :root { --blue: #4267B2; --teal: #4ECDC4; --red: #FF6B6B; --dark: #2c3e50; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif;
         background: #f5f7fa; color: var(--dark); line-height: 1.6; padding: 2rem; }
  .container { max-width: 1100px; margin: auto; }
  h1 { font-size: 1.8rem; margin-bottom: .3rem; }
  .subtitle { color: #888; margin-bottom: 2rem; }
  .section { background: #fff; border-radius: 12px; padding: 1.5rem; margin-bottom: 1.5rem;
             box-shadow: 0 2px 8px rgba(0,0,0,.06); }
  .section h2 { font-size: 1.2rem; margin-bottom: 1rem; border-bottom: 2px solid var(--teal);
                 padding-bottom: .4rem; display: inline-block; }
  .kpi-row { display: flex; gap: 1rem; flex-wrap: wrap; margin-bottom: 1.5rem; }
  .kpi-card { flex: 1; min-width: 140px; background: #f8f9fa; border-radius: 10px;
              padding: 1rem; text-align: center; }
  .kpi-card .label { font-size: .8rem; color: #888; }
  .kpi-card .value { font-size: 1.5rem; font-weight: 700; margin-top: .2rem; }
  table { width: 100%; border-collapse: collapse; font-size: .85rem; margin-top: .8rem; }
  th { background: var(--dark); color: #fff; padding: .5rem .6rem; text-align: right; }
  th:first-child, td:first-child { text-align: left; }
  td { padding: .45rem .6rem; border-bottom: 1px solid #eee; text-align: right; }
  tr:hover td { background: #f0f4ff; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: .75rem;
           font-weight: 600; }
  .badge-good { background: #d4edda; color: #155724; }
  .badge-bad  { background: #f8d7da; color: #721c24; }
  .badge-warn { background: #fff3cd; color: #856404; }
  .chart-row { display: flex; flex-wrap: wrap; gap: 1.5rem; }
  .chart-row img { max-width: 100%; border-radius: 8px; }
  .action-item { padding: .5rem 0; border-bottom: 1px dashed #eee; }
  .none-msg { color: #aaa; font-style: italic; }
  .anomaly-item { padding: .4rem 0; border-bottom: 1px dashed #eee; font-size: .85rem; }
</style>
</head>
<body>
<div class="container">

<h1>📊 광고 성과 리포트</h1>
<p class="subtitle">데이터 기간: {{ date_range }} · 생성: {{ now }}</p>

<!-- KPI 요약 -->
<div class="kpi-row">
  <div class="kpi-card">
    <div class="label">총 지출</div>
    <div class="value">{{ total_cost }}</div>
  </div>
  <div class="kpi-card">
    <div class="label">총 매출</div>
    <div class="value">{{ total_revenue }}</div>
  </div>
  <div class="kpi-card">
    <div class="label">ROAS</div>
    <div class="value">{{ total_roas }}</div>
  </div>
  <div class="kpi-card">
    <div class="label">전환수</div>
    <div class="value">{{ total_conv }}</div>
  </div>
  <div class="kpi-card">
    <div class="label">CPA</div>
    <div class="value">{{ total_cpa }}</div>
  </div>
</div>

<!-- 캠페인 테이블 -->
<div class="section">
  <h2>캠페인별 성과</h2>
  {{ campaign_table }}
</div>

<!-- 차트 -->
{% if charts %}
<div class="section">
  <h2>성과 차트</h2>
  <div class="chart-row">
    {% for name, path in charts.items() %}
    <div><img src="{{ path }}" alt="{{ name }}"></div>
    {% endfor %}
  </div>
</div>
{% endif %}

<!-- 액션 추천 -->
<div class="section">
  <h2>액션 추천</h2>

  <h3 style="margin-top:.5rem;">💰 예산 증액 추천 <span class="badge badge-good">ROAS≥{{ target_roas }}, CPA≤{{ target_cpa }}</span></h3>
  {% if budget_up_html %}{{ budget_up_html }}{% else %}<p class="none-msg">해당 없음</p>{% endif %}

  <h3 style="margin-top:1rem;">🛑 중단/점검 추천 <span class="badge badge-bad">ROAS &lt; 1.0</span></h3>
  {% if stop_html %}{{ stop_html }}{% else %}<p class="none-msg">해당 없음</p>{% endif %}

  <h3 style="margin-top:1rem;">🚀 스케일업 가능 <span class="badge badge-warn">CTR↑ + 비용↓</span></h3>
  {% if scaleup_html %}{{ scaleup_html }}{% else %}<p class="none-msg">해당 없음</p>{% endif %}
</div>

<!-- 이상징후 -->
<div class="section">
  <h2>⚠ 이상징후 탐지</h2>
  {% if cpa_spike_html %}
  <h3>CPA 급등 — {{ cpa_spike_count }}건</h3>
  {{ cpa_spike_html }}
  {% endif %}
  {% if ctr_drop_html %}
  <h3 style="margin-top:1rem;">CTR 급락 — {{ ctr_drop_count }}건</h3>
  {{ ctr_drop_html }}
  {% endif %}
  {% if zero_conv_html %}
  <h3 style="margin-top:1rem;">노출 정상 + 전환 0 — {{ zero_conv_count }}건</h3>
  {{ zero_conv_html }}
  {% endif %}
  {% if not cpa_spike_html and not ctr_drop_html and not zero_conv_html %}
  <p class="none-msg">이상징후 없음</p>
  {% endif %}
</div>

<p style="text-align:center; color:#aaa; margin-top:2rem; font-size:.8rem;">
  Generated by analyze_ads.py · {{ now }}
</p>
</div>
</body>
</html>
"""


def df_to_html(df, float_cols=None, int_cols=None):
    if df is None or df.empty:
        return ""
    d = df.copy()
    if float_cols:
        for c in float_cols:
            if c in d.columns:
                d[c] = d[c].apply(lambda x: f"{x:.2f}" if pd.notna(x) else "-")
    if int_cols:
        for c in int_cols:
            if c in d.columns:
                d[c] = d[c].apply(lambda x: f"{x:,.0f}" if pd.notna(x) else "-")
    return d.to_html(index=False, classes="", border=0, na_rep="-")


def generate_html(data, camp_agg, budget_up, stop_df, scaleup,
                  cpa_spike, ctr_drop, zero_conv, charts):
    from jinja2 import Template
    tmpl = Template(HTML_TEMPLATE)

    d_min = data["날짜"].min().strftime("%Y-%m-%d") if "날짜" in data.columns else "-"
    d_max = data["날짜"].max().strftime("%Y-%m-%d") if "날짜" in data.columns else "-"
    date_range = d_min if d_min == d_max else f"{d_min} ~ {d_max}"

    total_cost = data["비용"].sum() if "비용" in data.columns else 0
    total_conv = data["전환수"].sum() if "전환수" in data.columns else 0
    total_rev = data["전환매출"].sum() if "전환매출" in data.columns else 0
    total_roas = total_rev / total_cost if total_cost > 0 else 0
    total_cpa = total_cost / total_conv if total_conv > 0 else 0

    float_cols = ["CTR", "CVR", "ROAS"]
    int_cols = ["노출수", "클릭수", "비용", "전환수", "전환매출", "CPA", "장바구니"]

    html = tmpl.render(
        date_range=date_range,
        now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        total_cost=f"{total_cost:,.0f}원",
        total_revenue=f"{total_rev:,.0f}원",
        total_roas=f"{total_roas:.2f}",
        total_conv=f"{total_conv:,.0f}건",
        total_cpa=f"{total_cpa:,.0f}원",
        campaign_table=df_to_html(camp_agg, float_cols=float_cols, int_cols=int_cols),
        charts=charts,
        target_roas=TARGET_ROAS,
        target_cpa=f"{TARGET_CPA:,}원",
        budget_up_html=df_to_html(budget_up, float_cols=float_cols, int_cols=int_cols),
        stop_html=df_to_html(stop_df, float_cols=float_cols, int_cols=int_cols) if len(stop_df) else "",
        scaleup_html=df_to_html(scaleup, float_cols=float_cols, int_cols=int_cols),
        cpa_spike_html=df_to_html(cpa_spike) if len(cpa_spike) else "",
        cpa_spike_count=len(cpa_spike),
        ctr_drop_html=df_to_html(ctr_drop) if len(ctr_drop) else "",
        ctr_drop_count=len(ctr_drop),
        zero_conv_html=df_to_html(zero_conv) if len(zero_conv) else "",
        zero_conv_count=len(zero_conv),
    )

    filename = f"daily_report_{d_max}.html"
    with open(filename, "w", encoding="utf-8") as f:
        f.write(html)
    return filename


# ═══════════════════════════════════════════════════════════
# 메인
# ═══════════════════════════════════════════════════════════

def parse_args():
    """명령줄 인자 파싱"""
    args = sys.argv[1:]
    today = datetime.now().strftime("%Y-%m-%d")

    # CSV 모드
    if "--csv" in args:
        return "csv", None, None

    # 인자 없음 → API 모드, 오늘 하루
    if not args:
        return "api", today, today

    # 숫자 하나 → 최근 N일
    if len(args) == 1 and args[0].isdigit():
        days = int(args[0])
        date_start = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        return "api", date_start, today

    # 날짜 두 개 → 기간 지정
    if len(args) >= 2:
        return "api", args[0], args[1]

    return "api", today, today


def main():
    mode, date_start, date_end = parse_args()

    print("\n🔍 데이터 로딩 중...")

    if mode == "api":
        data = fetch_meta_api(date_start, date_end)
    else:
        data = load_data()
        print(f"  ✓ 활성 캠페인 {len(data)}개 로드 완료")

    print()

    camp_agg = campaign_summary(data)
    budget_up, stop_df, scaleup = action_recommendations(data)
    cpa_spike, ctr_drop, zero_conv = detect_anomalies(data)

    # 터미널 출력
    print_terminal_report(data, camp_agg, budget_up, stop_df, scaleup,
                          cpa_spike, ctr_drop, zero_conv)

    # 차트 생성
    charts = make_charts(data, camp_agg)
    if charts:
        print(f"✓ 차트 생성: {list(charts.values())}")

    # HTML 리포트
    html_file = generate_html(data, camp_agg, budget_up, stop_df, scaleup,
                              cpa_spike, ctr_drop, zero_conv, charts)
    print(f"✓ HTML 리포트: {html_file}")


if __name__ == "__main__":
    main()

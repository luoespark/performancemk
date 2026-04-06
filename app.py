"""
Meta 광고 성과 분석기 — MVP
============================
사용법: streamlit run app.py
"""

import io
import streamlit as st
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker

# ─── 페이지 설정 ─────────────────────────────────────────
st.set_page_config(
    page_title="Meta 광고 성과 분석기",
    page_icon="📊",
    layout="wide",
)

# ─── 기본 설정값 ─────────────────────────────────────────
DEFAULT_TARGET_ROAS = 2.0
DEFAULT_TARGET_CPA = 15000

plt.rcParams["font.family"] = "sans-serif"
plt.rcParams["axes.unicode_minus"] = False

# ─── 한글 폰트 설정 (배포 환경 대응) ─────────────────────
import platform
if platform.system() == "Darwin":
    plt.rcParams["font.family"] = "AppleGothic"
elif platform.system() == "Windows":
    plt.rcParams["font.family"] = "Malgun Gothic"
else:
    # Linux (Streamlit Cloud 등) — 한글 폰트 없을 수 있음
    try:
        import subprocess
        subprocess.run(["fc-list", ":lang=ko"], capture_output=True, check=True)
        plt.rcParams["font.family"] = "NanumGothic"
    except Exception:
        pass  # 한글 깨질 수 있지만 동작은 함


# ═══════════════════════════════════════════════════════════
# 데이터 처리
# ═══════════════════════════════════════════════════════════

# Meta 광고관리자 CSV에서 나오는 컬럼명 → 내부 컬럼명
COLUMN_ALIASES = {
    # 한국어 Meta 광고관리자
    "보고 시작": "날짜",
    "캠페인 이름": "캠페인명",
    "지출 금액 (KRW)": "비용",
    "CTR(링크 클릭률)": "CTR",
    "CPM(1,000회 노출당 비용) (KRW)": "CPM",
    "결과": "전환수",
    "구매 ROAS(광고 지출 대비 수익률)": "ROAS",
    "장바구니에 담기": "장바구니",
    # 영문 Meta Ads Manager
    "Reporting starts": "날짜",
    "Campaign name": "캠페인명",
    "Amount spent (KRW)": "비용",
    "Amount spent": "비용",
    "CTR (link click-through rate)": "CTR",
    "CPM (cost per 1,000 impressions)": "CPM",
    "Results": "전환수",
    "Purchase ROAS (return on ad spend)": "ROAS",
    "Website purchases ROAS": "ROAS",
    "Adds to cart": "장바구니",
    # 이미 우리 형식인 경우
    "날짜": "날짜",
    "캠페인명": "캠페인명",
    "비용": "비용",
    "전환수": "전환수",
    "전환매출": "전환매출",
    "노출수": "노출수",
    "클릭수": "클릭수",
}


def process_csv(uploaded_file):
    """업로드된 CSV 파일을 읽고 정규화"""
    # 여러 인코딩 시도
    for enc in ["utf-8-sig", "utf-8", "cp949", "euc-kr"]:
        try:
            uploaded_file.seek(0)
            df = pd.read_csv(uploaded_file, encoding=enc)
            break
        except (UnicodeDecodeError, Exception):
            continue
    else:
        return None, "CSV 파일을 읽을 수 없습니다. 인코딩을 확인해주세요."

    # 컬럼 매핑
    rename_map = {}
    for orig_col in df.columns:
        clean = orig_col.strip()
        if clean in COLUMN_ALIASES:
            rename_map[orig_col] = COLUMN_ALIASES[clean]
    df = df.rename(columns=rename_map)

    # 날짜
    if "날짜" in df.columns:
        df["날짜"] = pd.to_datetime(df["날짜"], errors="coerce")

    # 숫자 변환
    for col in ["비용", "CPM", "CTR", "전환수", "ROAS", "장바구니", "노출수", "클릭수", "전환매출"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    # 비용 0 제외
    if "비용" in df.columns:
        df = df[df["비용"] > 0].copy()

    if len(df) == 0:
        return None, "비용이 0보다 큰 캠페인이 없습니다. 활성 캠페인 데이터가 있는 CSV를 올려주세요."

    # 파생 지표 계산
    if "비용" in df.columns and "CPM" in df.columns and "노출수" not in df.columns:
        df["노출수"] = (df["비용"] / df["CPM"].replace(0, float("nan")) * 1000).fillna(0).astype(int)

    if "노출수" in df.columns and "CTR" in df.columns and "클릭수" not in df.columns:
        df["클릭수"] = (df["노출수"] * df["CTR"] / 100).fillna(0).astype(int)

    if "ROAS" in df.columns and "비용" in df.columns and "전환매출" not in df.columns:
        df["전환매출"] = (df["ROAS"] * df["비용"]).fillna(0)

    if "전환수" in df.columns and "비용" in df.columns and "CPA" not in df.columns:
        df["CPA"] = df["비용"] / df["전환수"].replace(0, float("nan"))

    if "전환수" in df.columns and "클릭수" in df.columns and "CVR" not in df.columns:
        df["CVR"] = (df["전환수"] / df["클릭수"].replace(0, float("nan")) * 100)

    return df, None


def campaign_summary(data):
    metrics = {}
    for col in ["노출수", "클릭수", "비용", "전환수", "전환매출", "장바구니"]:
        if col in data.columns:
            metrics[col] = (col, "sum")
    for col in ["CTR", "ROAS"]:
        if col in data.columns:
            metrics[col] = (col, "mean")

    agg = data.groupby("캠페인명").agg(**metrics).reset_index()
    if "비용" in agg.columns and "전환수" in agg.columns:
        agg["CPA"] = agg["비용"] / agg["전환수"].replace(0, float("nan"))
    return agg


def detect_anomalies(data):
    cpa_spike, ctr_drop, zero_conv = [], [], []

    if "날짜" not in data.columns or data["날짜"].nunique() < 2:
        # 하루치: 노출 정상 + 전환 0만 체크
        if "노출수" in data.columns and "전환수" in data.columns:
            for _, r in data.iterrows():
                if r["노출수"] > 0 and r["전환수"] == 0:
                    zero_conv.append({
                        "캠페인명": r["캠페인명"],
                        "노출수": int(r["노출수"]),
                    })
        return cpa_spike, ctr_drop, zero_conv

    daily = data.groupby(["캠페인명", "날짜"]).agg(
        비용=("비용", "sum"), 전환수=("전환수", "sum"),
        노출수=("노출수", "sum"), 클릭수=("클릭수", "sum"),
    ).reset_index()
    daily["CPA"] = daily["비용"] / daily["전환수"].replace(0, float("nan"))
    daily["CTR"] = (daily["클릭수"] / daily["노출수"].replace(0, float("nan"))) * 100
    daily = daily.sort_values(["캠페인명", "날짜"])

    for cn, grp in daily.groupby("캠페인명"):
        grp = grp.reset_index(drop=True)
        for i in range(1, len(grp)):
            prev, curr = grp.iloc[i - 1], grp.iloc[i]
            if pd.notna(prev["CPA"]) and prev["CPA"] > 0 and pd.notna(curr["CPA"]):
                change = (curr["CPA"] - prev["CPA"]) / prev["CPA"]
                if change >= 0.3:
                    cpa_spike.append({
                        "캠페인명": cn,
                        "날짜": curr["날짜"].strftime("%Y-%m-%d"),
                        "전일 CPA": f"{prev['CPA']:,.0f}원",
                        "당일 CPA": f"{curr['CPA']:,.0f}원",
                        "변동률": f"+{change:.0%}",
                    })
            if pd.notna(prev["CTR"]) and prev["CTR"] > 0 and pd.notna(curr["CTR"]):
                change = (prev["CTR"] - curr["CTR"]) / prev["CTR"]
                if change >= 0.5:
                    ctr_drop.append({
                        "캠페인명": cn,
                        "날짜": curr["날짜"].strftime("%Y-%m-%d"),
                        "전일 CTR": f"{prev['CTR']:.2f}%",
                        "당일 CTR": f"{curr['CTR']:.2f}%",
                        "변동률": f"-{change:.0%}",
                    })
        latest = grp.iloc[-1]
        if latest["노출수"] > 0 and latest["전환수"] == 0:
            zero_conv.append({
                "캠페인명": cn,
                "노출수": int(latest["노출수"]),
            })

    return cpa_spike, ctr_drop, zero_conv


# ═══════════════════════════════════════════════════════════
# 차트
# ═══════════════════════════════════════════════════════════

def chart_roas(camp_df, target_roas):
    plot_data = camp_df.dropna(subset=["ROAS"]).sort_values("ROAS", ascending=True)
    if plot_data.empty:
        return None
    fig, ax = plt.subplots(figsize=(8, max(2.5, len(plot_data) * 0.7)))
    colors = ["#4267B2" if r >= target_roas else "#FF6B6B" for r in plot_data["ROAS"]]
    ax.barh(plot_data["캠페인명"], plot_data["ROAS"], color=colors, edgecolor="white", height=0.6)
    ax.axvline(x=target_roas, color="red", linestyle="--", linewidth=1.5, label=f"Target ({target_roas})")
    ax.set_xlabel("ROAS")
    ax.legend()
    plt.tight_layout()
    return fig


def chart_cost_revenue(camp_df):
    plot_data = camp_df.dropna(subset=["비용"])
    if plot_data.empty or "전환매출" not in plot_data.columns:
        return None
    fig, ax = plt.subplots(figsize=(8, max(2.5, len(plot_data) * 0.7)))
    y = range(len(plot_data))
    ax.barh([i - 0.15 for i in y], plot_data["비용"], height=0.3, color="#FF6B6B", label="Cost", alpha=0.85)
    ax.barh([i + 0.15 for i in y], plot_data["전환매출"], height=0.3, color="#4ECDC4", label="Revenue", alpha=0.85)
    ax.set_yticks(list(y))
    ax.set_yticklabels(plot_data["캠페인명"])
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x/10000:,.0f}만"))
    ax.legend()
    plt.tight_layout()
    return fig


def chart_cpa(camp_df, target_cpa):
    plot_data = camp_df.dropna(subset=["CPA"]).sort_values("CPA", ascending=True)
    if plot_data.empty:
        return None
    fig, ax = plt.subplots(figsize=(8, max(2.5, len(plot_data) * 0.7)))
    colors = ["#4ECDC4" if c <= target_cpa else "#FF6B6B" for c in plot_data["CPA"]]
    ax.barh(plot_data["캠페인명"], plot_data["CPA"], color=colors, edgecolor="white", height=0.6)
    ax.axvline(x=target_cpa, color="red", linestyle="--", linewidth=1.5, label=f"Target ({target_cpa:,})")
    ax.set_xlabel("CPA")
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.legend()
    plt.tight_layout()
    return fig


def chart_daily_trend(data):
    if "날짜" not in data.columns or data["날짜"].nunique() < 2:
        return None
    daily = data.groupby("날짜").agg(비용=("비용", "sum"), 전환매출=("전환매출", "sum")).reset_index()
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(daily["날짜"], daily["전환매출"], marker="o", color="#4ECDC4", label="Revenue", linewidth=2)
    ax.plot(daily["날짜"], daily["비용"], marker="s", color="#FF6B6B", linestyle="--", label="Cost", linewidth=2, alpha=0.7)
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x/10000:,.0f}만"))
    ax.legend()
    ax.grid(alpha=0.3)
    plt.tight_layout()
    return fig


# ═══════════════════════════════════════════════════════════
# UI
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


def show_report(data, target_roas, target_cpa):
    """분석 결과를 Streamlit으로 출력"""

    camp = campaign_summary(data)

    # ── KPI 카드 ──
    total_cost = data["비용"].sum()
    total_conv = data["전환수"].sum() if "전환수" in data.columns else 0
    total_rev = data["전환매출"].sum() if "전환매출" in data.columns else 0
    total_roas = total_rev / total_cost if total_cost > 0 else 0
    total_cpa = total_cost / total_conv if total_conv > 0 else 0
    total_cart = data["장바구니"].sum() if "장바구니" in data.columns else 0

    cols = st.columns(5)
    cols[0].metric("총 지출", f"{total_cost:,.0f}원")
    cols[1].metric("총 매출", f"{total_rev:,.0f}원")
    cols[2].metric("ROAS", f"{total_roas:.2f}", delta=f"{'✅ 목표달성' if total_roas >= target_roas else '⚠️ 목표미달'}")
    cols[3].metric("전환수", f"{total_conv:,.0f}건")
    cols[4].metric("CPA", f"{total_cpa:,.0f}원", delta=f"{'✅' if total_cpa <= target_cpa else '⚠️ 초과'}")

    st.divider()

    # ── 캠페인별 성과 테이블 ──
    st.subheader("📋 캠페인별 성과")

    display_cols = ["캠페인명"]
    col_config = {"캠페인명": st.column_config.TextColumn("캠페인명", width="large")}

    for col_name in ["비용", "전환매출", "ROAS", "전환수", "CPA", "CTR", "장바구니"]:
        if col_name in camp.columns:
            display_cols.append(col_name)
            if col_name in ["비용", "전환매출", "CPA"]:
                col_config[col_name] = st.column_config.NumberColumn(col_name, format="%,.0f원")
            elif col_name in ["CTR"]:
                col_config[col_name] = st.column_config.NumberColumn(col_name, format="%.2f%%")
            elif col_name in ["ROAS"]:
                col_config[col_name] = st.column_config.NumberColumn(col_name, format="%.2f")

    # 상태 표시 컬럼 추가
    camp_display = camp[display_cols].copy()
    if "ROAS" in camp_display.columns:
        camp_display["상태"] = camp["ROAS"].apply(
            lambda x: "✅ 목표달성" if pd.notna(x) and x >= target_roas
            else ("🔴 적자" if pd.notna(x) and x < 1.0 else "⚠️ 목표미달")
        )

    st.dataframe(
        camp_display.sort_values("비용", ascending=False) if "비용" in camp_display.columns else camp_display,
        use_container_width=True,
        hide_index=True,
        column_config=col_config,
    )

    st.divider()

    # ── 차트 ──
    st.subheader("📊 성과 차트")
    tab1, tab2, tab3, tab4 = st.tabs(["ROAS", "비용 vs 매출", "CPA", "일별 추이"])

    with tab1:
        fig = chart_roas(camp, target_roas)
        if fig:
            st.pyplot(fig)
            plt.close(fig)
        else:
            st.info("ROAS 데이터가 없습니다.")

    with tab2:
        fig = chart_cost_revenue(camp)
        if fig:
            st.pyplot(fig)
            plt.close(fig)
        else:
            st.info("비용/매출 데이터가 없습니다.")

    with tab3:
        fig = chart_cpa(camp, target_cpa)
        if fig:
            st.pyplot(fig)
            plt.close(fig)
        else:
            st.info("CPA 데이터가 없습니다.")

    with tab4:
        fig = chart_daily_trend(data)
        if fig:
            st.pyplot(fig)
            plt.close(fig)
        else:
            st.info("일별 추이를 보려면 여러 날짜의 데이터가 필요합니다.")

    st.divider()

    # ── 액션 추천 ──
    st.subheader("🎯 액션 추천")

    col_left, col_right = st.columns(2)

    with col_left:
        # 예산 증액
        st.markdown(f"**💰 예산 증액 추천** (ROAS≥{target_roas}, CPA≤{target_cpa:,}원)")
        if "ROAS" in camp.columns and "CPA" in camp.columns:
            budget_up = camp[(camp["ROAS"] >= target_roas) & (camp["CPA"] <= target_cpa)]
            if len(budget_up):
                for _, r in budget_up.iterrows():
                    st.success(f"**{r['캠페인명']}**  \nROAS {r['ROAS']:.2f} · CPA {r['CPA']:,.0f}원")
            else:
                st.caption("해당 없음")
        else:
            st.caption("데이터 부족")

        # 스케일업
        st.markdown("**🚀 스케일업 가능** (CTR↑ + 비용↓)")
        if "CTR" in camp.columns and "비용" in camp.columns and len(camp) >= 2:
            ctr_median = camp["CTR"].median()
            cost_median = camp["비용"].median()
            scaleup = camp[(camp["CTR"] >= ctr_median) & (camp["비용"] <= cost_median)]
            if len(scaleup):
                for _, r in scaleup.iterrows():
                    st.info(f"**{r['캠페인명']}**  \nCTR {r['CTR']:.2f}% · 비용 {r['비용']:,.0f}원")
            else:
                st.caption("해당 없음")
        else:
            st.caption("데이터 부족")

    with col_right:
        # 중단 추천
        st.markdown("**🛑 중단/점검 추천** (ROAS < 1.0)")
        if "ROAS" in camp.columns:
            stop = camp[camp["ROAS"] < 1.0]
            if len(stop):
                for _, r in stop.iterrows():
                    st.error(f"**{r['캠페인명']}**  \nROAS {r['ROAS']:.2f}")
            else:
                st.caption("해당 없음")
        else:
            st.caption("데이터 부족")

    st.divider()

    # ── 이상징후 ──
    st.subheader("⚠️ 이상징후 탐지")
    cpa_spike, ctr_drop, zero_conv = detect_anomalies(data)

    has_anomaly = False

    if cpa_spike:
        has_anomaly = True
        st.markdown(f"**CPA 급등 (전일 대비 +30% 이상)** — {len(cpa_spike)}건")
        st.dataframe(pd.DataFrame(cpa_spike), use_container_width=True, hide_index=True)

    if ctr_drop:
        has_anomaly = True
        st.markdown(f"**CTR 급락 (전일 대비 -50% 이상)** — {len(ctr_drop)}건")
        st.dataframe(pd.DataFrame(ctr_drop), use_container_width=True, hide_index=True)

    if zero_conv:
        has_anomaly = True
        st.markdown(f"**노출 정상 + 전환 0** — {len(zero_conv)}건")
        st.dataframe(pd.DataFrame(zero_conv), use_container_width=True, hide_index=True)

    if not has_anomaly:
        st.success("이상징후가 감지되지 않았습니다.")

    if "날짜" in data.columns and data["날짜"].nunique() < 2:
        st.info("💡 하루치 데이터만 있어 전일 대비 비교(CPA 급등/CTR 급락)는 분석되지 않았습니다. 여러 날짜의 CSV를 업로드하면 추이 분석이 가능합니다.")


# ═══════════════════════════════════════════════════════════
# 메인 앱
# ═══════════════════════════════════════════════════════════

def main():
    st.title("📊 Meta 광고 성과 분석기")
    st.caption("Meta 광고관리자에서 다운받은 CSV를 업로드하면 성과 리포트를 자동으로 생성합니다.")

    # ── 사이드바 ──
    with st.sidebar:
        st.header("⚙️ 설정")
        target_roas = st.number_input("목표 ROAS", value=DEFAULT_TARGET_ROAS, min_value=0.1, step=0.1)
        target_cpa = st.number_input("목표 CPA (원)", value=DEFAULT_TARGET_CPA, min_value=1000, step=1000)

        st.divider()
        st.header("📁 CSV 업로드")
        uploaded_files = st.file_uploader(
            "Meta 광고관리자 CSV",
            type=["csv"],
            accept_multiple_files=True,
            help="광고관리자 → 광고 보고서 → 내보내기 → CSV에서 다운받은 파일",
        )

        st.divider()
        st.markdown("""
        **CSV 다운로드 방법**
        1. Meta 광고관리자 접속
        2. 광고 보고서(Ads Reporting) 이동
        3. 원하는 지표 설정
        4. 내보내기 → CSV 다운로드
        5. 여기에 업로드!
        """)

    # ── 메인 영역 ──
    if not uploaded_files:
        st.markdown("---")
        st.markdown("""
        ### 사용 방법

        1. **왼쪽 사이드바**에서 Meta 광고관리자 CSV 파일을 업로드하세요
        2. 목표 ROAS와 CPA를 설정하세요
        3. 자동으로 분석 리포트가 생성됩니다!

        ---

        ### 지원하는 지표

        | 지표 | 설명 |
        |------|------|
        | **ROAS** | 광고비 1원당 벌어들인 매출 (높을수록 좋음) |
        | **CPA** | 전환 1건당 들어간 비용 (낮을수록 좋음) |
        | **CTR** | 광고를 본 사람 중 클릭한 비율 |
        | **CVR** | 클릭한 사람 중 구매한 비율 |

        ---

        ✅ Meta 광고관리자에서 내보낸 **한국어/영어** CSV 모두 지원합니다.
        """)
        return

    # 파일 처리
    all_frames = []
    for uf in uploaded_files:
        df, err = process_csv(uf)
        if err:
            st.error(f"❌ {uf.name}: {err}")
            continue
        all_frames.append(df)

    if not all_frames:
        st.error("분석할 수 있는 데이터가 없습니다.")
        return

    data = pd.concat(all_frames, ignore_index=True)

    # 날짜 범위 표시
    if "날짜" in data.columns:
        d_min = data["날짜"].min().strftime("%Y-%m-%d")
        d_max = data["날짜"].max().strftime("%Y-%m-%d")
        date_str = d_min if d_min == d_max else f"{d_min} ~ {d_max}"
        st.info(f"📅 데이터 기간: **{date_str}** · 활성 캠페인: **{data['캠페인명'].nunique()}**개")

    show_report(data, target_roas, target_cpa)


if __name__ == "__main__":
    main()

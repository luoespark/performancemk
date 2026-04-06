"""테스트용 샘플 CSV 데이터 생성 스크립트"""
import csv
import random
from datetime import datetime, timedelta

random.seed(42)

CAMPAIGNS = {
    "meta": [
        ("브랜드_인지도_봄시즌", ["2534_여성_관심사", "2534_남성_관심사", "3544_여성_리타겟"]),
        ("전환_신규고객_4월", ["LAL_구매자_1%", "LAL_구매자_3%", "관심사_뷰티"]),
        ("리타겟팅_장바구니", ["장바구니_7일", "장바구니_14일"]),
    ],
    "tiktok": [
        ("틱톡_브랜드_챌린지", ["UGC_영상A", "UGC_영상B", "인플루언서_콜라보"]),
        ("틱톡_전환_4월", ["스파크애즈_리뷰", "스파크애즈_언박싱", "일반_제품소개"]),
        ("틱톡_리타겟팅", ["조회자_7일", "조회자_14일"]),
    ],
}

CREATIVES = [
    "영상_15s_제품클로즈업", "영상_30s_라이프스타일", "영상_15s_할인강조",
    "이미지_싱글_모델컷", "이미지_캐러셀_제품3종", "영상_60s_리뷰형",
    "영상_15s_ASMR", "이미지_싱글_감성컷", "영상_30s_비포애프터",
    "영상_15s_틱톡트렌드",
]

AGE_GROUPS = ["18-24", "25-34", "35-44", "45-54", "55+"]
START_DATE = datetime(2026, 3, 28)
DAYS = 10


def generate_csv(filename, channel):
    rows = []
    for day_offset in range(DAYS):
        date = START_DATE + timedelta(days=day_offset)
        date_str = date.strftime("%Y-%m-%d")
        for campaign_name, adsets in CAMPAIGNS[channel]:
            for adset_name in adsets:
                for age in AGE_GROUPS:
                    creative = random.choice(CREATIVES)
                    impressions = random.randint(500, 50000)
                    ctr_base = random.uniform(0.005, 0.06)
                    clicks = max(1, int(impressions * ctr_base))
                    cost = round(clicks * random.uniform(200, 1500), 0)
                    cvr = random.uniform(0.005, 0.08)
                    conversions = max(0, int(clicks * cvr))

                    # 일부 캠페인에 이상징후 삽입
                    if day_offset == 8 and "리타겟팅" in campaign_name and age == "25-34":
                        conversions = 0  # 노출 정상 + 전환 0
                    if day_offset == 7 and "전환" in campaign_name and age == "35-44":
                        cost = cost * 3  # CPA 급등

                    revenue = round(conversions * random.uniform(15000, 80000), 0) if conversions > 0 else 0

                    rows.append([
                        campaign_name, adset_name, creative,
                        impressions, clicks, cost, conversions, revenue,
                        age, date_str,
                    ])

    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "캠페인명", "광고세트명", "소재명",
            "노출수", "클릭수", "비용", "전환수", "전환매출",
            "연령대", "날짜",
        ])
        writer.writerows(rows)
    print(f"✓ {filename} 생성 완료 ({len(rows)}행)")


generate_csv("meta_ads.csv", "meta")
generate_csv("tiktok_ads.csv", "tiktok")

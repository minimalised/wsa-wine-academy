"""Google Ads API에서 시트 원본 탭(구글_*) 형식의 행을 가져온다."""
import datetime as dt
import os

from google.ads.googleads.client import GoogleAdsClient

DEVICE = {
    "DESKTOP": "컴퓨터",
    "MOBILE": "휴대전화",
    "TABLET": "태블릿",
    "CONNECTED_TV": "TV 화면",
    "OTHER": "기타",
}

AGE = {
    "AGE_RANGE_18_24": "만 18~24세",
    "AGE_RANGE_25_34": "만 25~34세",
    "AGE_RANGE_35_44": "만 35~44세",
    "AGE_RANGE_45_54": "만 45~54세",
    "AGE_RANGE_55_64": "만 55~64세",
    "AGE_RANGE_65_UP": "65세 이상",
    "AGE_RANGE_UNDETERMINED": "알 수 없음",
}

GENDER = {"MALE": "남성", "FEMALE": "여성", "UNDETERMINED": "알 수 없음"}

# 노출·클릭·비용은 리소스에서 그대로 가져온다.
BASE_METRICS = "metrics.impressions, metrics.clicks, customer.currency_code, metrics.cost_micros"
# 전환은 "모든 전환" 중 구매(PURCHASE) 분류 액션만 센다(2026-12-01 결정).
# 모든 전환 전체에는 page_view·view_item 같은 GA4 행동이 섞여 월 수천 건으로 부풀고,
# 주요 전환("전환" 열)만 쓰면 보조로 설정된 구매 액션(예: 11/23 이후 "구매")이 0으로 빠진다.
CONVERSION_CATEGORIES = ("PURCHASE",)


def _client():
    config = {
        "developer_token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"],
        "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_ADS_REFRESH_TOKEN"],
        "use_proto_plus": True,
    }
    login_id = os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "").replace("-", "")
    if login_id:
        config["login_customer_id"] = login_id
    return GoogleAdsClient.load_from_dict(config)


class GoogleAds:
    def __init__(self):
        self.client = _client()
        self.service = self.client.get_service("GoogleAdsService")
        self.customer_id = os.environ["GOOGLE_ADS_CUSTOMER_ID"].replace("-", "")

    def _search(self, query):
        stream = self.service.search_stream(customer_id=self.customer_id, query=query)
        for batch in stream:
            yield from batch.results

    def _rows(self, fields, resource, start, end, key):
        """fields 단위로 [키..., 노출수, 클릭수, 통화 코드, 비용, 전환, 전환 가치] 행을 만든다.

        전환 액션 분류 세그먼트는 노출·클릭 지표와 한 쿼리에 넣을 수 없어서 두 번 조회해 키로 합친다.
        광고그룹 단위로 나뉘어 나오는 행은 키 기준으로 먼저 합친 뒤 전환을 붙인다.
        """
        where = f"WHERE segments.date BETWEEN '{start:%Y-%m-%d}' AND '{end:%Y-%m-%d}'"
        base = _sum_rows(
            [
                [*key(r), r.metrics.impressions, r.metrics.clicks, r.customer.currency_code,
                 round(r.metrics.cost_micros / 1_000_000)]
                for r in self._search(
                    f"SELECT {fields}, {BASE_METRICS} FROM {resource} {where} AND metrics.impressions > 0"
                )
            ],
            key_len=len(key_fields(fields)),
        )
        categories = ", ".join(f"'{c}'" for c in CONVERSION_CATEGORIES)
        conv = {}
        for r in self._search(
            f"SELECT {fields}, segments.conversion_action_category, "
            f"metrics.all_conversions, metrics.all_conversions_value FROM {resource} {where} "
            f"AND segments.conversion_action_category IN ({categories})"
        ):
            c = conv.setdefault(tuple(key(r)), [0.0, 0.0])
            c[0] += r.metrics.all_conversions
            c[1] += r.metrics.all_conversions_value
        n = len(key_fields(fields))
        return [
            [*row, round(conv.get(tuple(row[:n]), (0, 0))[0], 2), round(conv.get(tuple(row[:n]), (0, 0))[1], 2)]
            for row in base
        ]

    def campaign_monthly(self, start, end):
        """구글_일반: 월, 캠페인, 노출수, 클릭수, 통화 코드, 비용, 전환, 전환 가치"""
        return self._rows(
            "segments.month, campaign.name", "campaign", start, end,
            lambda r: [_date(r.segments.month), r.campaign.name],
        )

    def keyword_monthly(self, start, end):
        """구글_일반_키워드: 월, 캠페인, 검색 키워드, 노출수 ~ 전환 가치"""
        return self._rows(
            "segments.month, campaign.name, ad_group_criterion.keyword.text", "keyword_view", start, end,
            lambda r: [_date(r.segments.month), r.campaign.name, r.ad_group_criterion.keyword.text],
        )

    def conversion_action_summary(self, start, end):
        """월 × 전환 액션별 모든 전환·주요 전환 합계. 시트에는 쓰지 않고 로그로만 남긴다."""
        q = (
            "SELECT segments.month, segments.conversion_action_name, segments.conversion_action_category, "
            "metrics.all_conversions, metrics.all_conversions_value, metrics.conversions "
            f"FROM customer WHERE segments.date BETWEEN '{start:%Y-%m-%d}' AND '{end:%Y-%m-%d}'"
        )
        return [
            [r.segments.month, r.segments.conversion_action_name, r.segments.conversion_action_category.name,
             round(r.metrics.all_conversions, 2), round(r.metrics.all_conversions_value), round(r.metrics.conversions, 2)]
            for r in self._search(q)
        ]

    def device_daily(self, start, end):
        """구글_일자별_기기: 일, 캠페인, 기기, 노출수 ~ 전환 가치"""
        return self._rows(
            "segments.date, campaign.name, segments.device", "campaign", start, end,
            lambda r: [_date(r.segments.date), r.campaign.name,
                       DEVICE.get(r.segments.device.name, r.segments.device.name)],
        )

    def age_monthly(self, start, end):
        """구글_연령: 월, 캠페인, 연령, 노출수 ~ 전환 가치"""
        return self._rows(
            "segments.month, campaign.name, ad_group_criterion.age_range.type", "age_range_view", start, end,
            lambda r: [_date(r.segments.month), r.campaign.name,
                       AGE.get(r.ad_group_criterion.age_range.type_.name, r.ad_group_criterion.age_range.type_.name)],
        )

    def gender_monthly(self, start, end):
        """구글_성별: 월, 캠페인, 성별, 노출수 ~ 전환 가치"""
        return self._rows(
            "segments.month, campaign.name, ad_group_criterion.gender.type", "gender_view", start, end,
            lambda r: [_date(r.segments.month), r.campaign.name,
                       GENDER.get(r.ad_group_criterion.gender.type_.name, r.ad_group_criterion.gender.type_.name)],
        )


def key_fields(fields):
    return [f.strip() for f in fields.split(",")]


def _date(s):
    return dt.date.fromisoformat(s)


def _sum_rows(rows, key_len):
    """광고그룹 단위로 나뉘어 나오는 행을 앞 key_len개 열 기준으로 합친다. 통화 코드 열은 그대로 둔다."""
    out = {}
    for row in rows:
        key = tuple(row[:key_len])
        if key not in out:
            out[key] = list(row)
            continue
        acc = out[key]
        for i in range(key_len, len(row)):
            if isinstance(row[i], (int, float)):
                acc[i] = round(acc[i] + row[i], 2)
    return list(out.values())

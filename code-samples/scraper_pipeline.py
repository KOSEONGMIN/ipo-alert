# 이 코드가 보여주는 것: 스크래핑 기반 서비스의 데이터 정합성 장치 두 가지.
# (1) 비정형 날짜를 문자열 비교가 안전한 형태로 정규화하는 함수
# (2) 두 소스의 종목명 불일치를 해결하는 식별자 탐색 폴백 체인의 골격
#
# 데이터 소스, 실제 셀렉터·API 주소·예외 맵 값은 [비공개] 처리했다.
import re
import requests


def _normalize_kdate(value):
    """
    날짜 문자열을 항상 zero-padded 'YYYY.MM.DD' 형태로 정규화한다.
    유효한 날짜 패턴이 아니면(예: '미정', '예정', 빈 값) '' 를 반환.

    소스가 주는 날짜는 구분자·자릿수·비정형 값이 제각각이다. 저장 전에
    이 형태로 통일해두면 DB에서 문자열 대소 비교만으로 날짜 로직
    (청약 중 판정, 오래된 데이터 정리 등)이 안전하게 동작한다.
    """
    if not value:
        return ""
    cleaned = str(value).replace("\xa0", " ").strip()
    m = re.search(r"(\d{4})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})", cleaned)
    if not m:
        return ""
    year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
    return f"{year}.{month:02d}.{day:02d}"


# ---------------------------------------------------------------------------
# 종목 식별자 탐색 폴백 체인
#
# 문제: 소스 A와 소스 B는 같은 회사를 다르게 표기한다. 스팩주가 특히 심하다.
#   예) "OO스팩13호" (소스 A) vs "OO제13호스팩" (소스 B)
# 해결: 싸고 확실한 방법부터 순서대로 시도하고, 각 단계의 실패는 다음 단계로 넘긴다.
# ---------------------------------------------------------------------------

# 1단계: 예외 맵 — 자동 탐색이 반복적으로 실패한 종목의 수동 매핑
KNOWN_ID_MAP = {
    # [비공개: 종목명 → 식별자 매핑]
}


def _find_id_via_autocomplete(company_name: str):
    """
    2단계: 소스 B의 자동완성 API로 식별자를 조회한다.
    브라우저가 필요 없어 가장 빠르고, 목록 페이지에 없는 종목도 조회된다.
    """
    try:
        resp = requests.get(
            "[비공개: 자동완성 API 엔드포인트]",
            params={"q": company_name},  # [비공개: 상세 파라미터]
            timeout=10,
        )
        items = [it for it in resp.json().get("items", []) if it.get("code")]
        clean = company_name.replace(" ", "")

        # 정확 일치를 우선하고, 없으면 부분 일치(포함 관계)로 폴백
        exact = [it for it in items if it.get("name", "").replace(" ", "") == clean]
        if exact:
            return exact[0]["code"]
        partial = [
            it for it in items
            if clean in it.get("name", "").replace(" ", "")
            or it.get("name", "").replace(" ", "") in clean
        ]
        return partial[0]["code"] if partial else None
    except Exception:
        return None  # 이 단계의 실패는 다음 폴백으로 넘긴다


def _fuzzy_match_spac(company_name: str, candidate: str) -> bool:
    """
    3단계(스팩주 전용): 표기가 달라도 "브랜드 + 회차 숫자"가 같으면 동일 종목으로 판정.
    예) "OO스팩13호" vs "OO제13호스팩" → 브랜드 "OO" 일치, 숫자 "13" 일치 → 매치
    """
    if "스팩" not in company_name or "스팩" not in candidate:
        return False
    nums_req = re.findall(r"\d+", company_name)
    nums_found = re.findall(r"\d+", candidate)
    brand = company_name.split("스팩")[0]
    return bool(nums_req and nums_found and nums_req[0] == nums_found[0] and brand in candidate)


def find_stock_id(company_name: str):
    """
    회사명으로 소스 B의 종목 식별자를 찾는다.
    1) 예외 맵 → 2) 자동완성 API → 3) 목록 페이지 스캔(+스팩 퍼지 매칭) → 4) 통합 검색
    """
    if company_name in KNOWN_ID_MAP:
        return KNOWN_ID_MAP[company_name]

    stock_id = _find_id_via_autocomplete(company_name)
    if stock_id:
        return stock_id

    # 4단계 폴백: headless 브라우저로 목록 페이지·통합 검색을 순회하며
    # 정확 일치 → 스팩 퍼지 매칭 순으로 후보를 판정한다.
    # [비공개: DOM 스캔 상세 — _fuzzy_match_spac을 후보 판정에 사용]
    return None

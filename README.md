# 코스피 시장 대시보드 (매일 자동 갱신)

한국투자증권(KIS) Open API로 평일 장 마감 뒤(16:10, 한국시간) 데이터를 받아 `docs/index.html`을 다시 만들고,
GitHub Pages로 보여 줍니다. 티스토리 홈 화면에는 iframe으로 붙입니다.

## 화면
- **오늘 시장**: 지수 KPI, 1년·100일 차트, 상승·하락 종목 수, 업종 지수, 41개 테마 히트맵, 코스피 업종별 시총 지도, 등락률·거래대금 상위, 뉴스
- **heon's up · heon's down 신호**: 코스피 종목의 주가·거래대금으로 계산한 상승·하락 신호와 종목별 추이. 75점 이상이 신호
- **3개월 자금 흐름**: 테마 대표 79종목의 14주 주가·거래대금으로 본 테마별 시총 변화
- **블로그용 축약 화면**: 주소 끝에 `?embed`를 붙이면 탭·표·뉴스·사이트 목록을 빼고 보여 줍니다.

## 처음 설정 (한 번만)
1. **KIS Open API 키 발급**: 한국투자증권 계좌 개설 → [KIS Developers](https://apiportal.koreainvestment.com)에서 실전투자 앱키·앱시크릿 발급.
2. **저장소 Secrets 등록**: Settings → Secrets and variables → Actions → New repository secret
   - `KIS_APP_KEY` = 앱키
   - `KIS_APP_SECRET` = 앱시크릿
3. **GitHub Pages 켜기**: Settings → Pages → Source: *Deploy from a branch* → Branch: `main`, 폴더 `/docs` → Save.
   무료 계정은 저장소가 공개(Public)여야 Pages를 쓸 수 있습니다. 키는 Secrets에만 있으므로 공개해도 노출되지 않습니다.
4. **첫 실행**: Actions → "대시보드 매일 갱신" → Run workflow. 이후 평일마다 자동 실행됩니다.

## 티스토리 홈 화면에 붙이기
관리 → 꾸미기 → 스킨 편집 → html 편집에서 홈 화면에 보일 위치(예: `<s_cover_group>` 위나 본문 영역 맨 위)에 넣습니다.

```html
<!-- KOSPI 대시보드 -->
<section class="kospi-dash" style="max-width:1200px;margin:0 auto 32px;padding:0 16px">
  <iframe id="kospiDash" src="https://doheon9105-png.github.io/kospi-dashboard/?embed" title="코스피 시장 대시보드"
          loading="lazy" style="width:100%;height:3800px;border:0;display:block;border-radius:12px"></iframe>
  <script>window.addEventListener('message',function(e){if(e.origin==='https://doheon9105-png.github.io'&&e.data&&e.data.kospiDashHeight){document.getElementById('kospiDash').style.height=e.data.kospiDashHeight+'px';}});</script>
</section>
<!-- /KOSPI 대시보드 -->
```

현재 블로그(assetcraft-1.tistory.com) 스킨에는 `<s_cover_group>` 바로 안쪽에 들어가 있어 홈 화면에서만 보입니다.
대시보드가 자기 높이를 알려 주므로 iframe 높이는 내용에 맞게 자동으로 바뀝니다. 빼려면 스킨 html에서 위 블록을 지우면 됩니다.

홈 화면에서만 보이게 하려면 스킨의 홈 전용 치환자(스킨마다 다름, 예: `<s_index_article_rep>` 바깥의 커버 영역) 안에 넣거나,
공지/고정 글을 HTML 모드로 쓰고 같은 iframe을 넣어도 됩니다.

## 구성
| 경로 | 내용 |
|---|---|
| `scripts/update.py` | KIS API 호출, 계산, 페이지 생성. 키가 없으면 저장된 값으로 페이지만 생성 |
| `scripts/heon.py` | heon's up·heon's down 계산. `.github/workflows/heon.yml`이 밤사이 돌려 아침 7시 전에 `docs/heon.json`을 갱신 |
| `config/universe.json` | 테마·종목·종목코드, 시총 지도에 쓰는 종목과 업종 |
| `state/*.json` | 마지막으로 받은 데이터(매 실행마다 갱신·커밋). 일부 호출이 실패하면 그 부분만 이전 값 유지 |
| `template/index.tpl.html` | 화면 템플릿 |
| `docs/` | 만들어진 페이지(GitHub Pages가 서비스) |

로컬에서 페이지만 다시 만들기: `python scripts/update.py --build-only`

투자 권유가 아닙니다.

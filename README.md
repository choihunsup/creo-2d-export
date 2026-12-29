# Creo 7.0 사내 표준 2D 내보내기 & 3D→2D 자동 변환기 가이드

이 저장소는 2026년 사내 발주도면의 실제 CAD 표준을 반영하여 구성한 **유압 매니폴드 3D(`STEP`/`PRT`) → 2D AutoCAD(`DXF`/`DWG`) 자동 변환 패키지**입니다.

> **참고**: 원본 `C:\PTC\pro_stds\` 및 `D:\최헌섭\최헌섭\최헌섭도면\` 파일은 일체 수정하지 않습니다.  
> **템플릿 안내**: 대용량 사내 도면 템플릿(`LIMSCO-41088-TEMPLET.dxf`, `LIMSCO-TEMPLET-CLEAN.dxf`)은 회사 로고·양식 포함으로 본 공개 저장소에서는 제외되어 있습니다. 로컬 실행 시 같은 폴더에 템플릿을 배치하거나 `--template <경로>` / `--no-template` 옵션을 사용하세요.

---

## 포함 파일
| 파일명 | 용도 |
| --- | --- |
| `step_to_2d_drawing.py` | 3D(`.stp`/`.step`/`.prt`) → 2D 6면 전개도 + 작업지시서 + 누진치수 + 지시선(`.dxf`, `.dwg`, `_preview.png`) 자동 생성기 |
| `sun_winner_cavity_db.json` | Sun / Winner A-시리즈 호환 22종 카트리지 밸브 캐비티 DB (`T-8A`~`T-34A`, Datum-A 기준 `L.S.` 규칙 포함) |
| `3D_to_2D_변환.bat` | 탐색기에서 `.stp`/`.step`/`.prt` 파일을 드래그&드롭해 즉시 실행하는 원클릭 배치 파일 |
| `dxf_export_limsco.pro` | Creo 7.0 → AutoCAD DXF/DWG 내보내기 시 사내 표준 레이어·선색·선종류·폰트 자동 매핑 파일 |
| `creo7_2d_export_config_snippet.pro` | Creo `config.pro` 하단에 추가할 권장 옵션 블록 (AutoCAD 2004/AC1018 포맷, 유니코드/MTEXT 등) |
| `README.md` | 설치·사용 가이드 및 주요 기능 문서 |

---

## 필수 환경 및 Python 패키지
- **Python 3.x** 및 필수 패키지 설치:
  ```bash
  pip install ezdxf numpy Pillow
  ```
- **선택 도구**:
  - AutoCAD LT 2015 (`accoreconsole.exe`) — 네이티브 AutoCAD 2004(`AC1018`) `.dwg` 자동 변환용
  - Creo 7.0 (`parametric.bat`) — `.prt` 입력 파일의 자동 STEP 추출용

---

## 주요 최신 기능
- **제3각법 6면 전개도**: `FRONT`, `TOP`, `BOTTOM`, `LEFT`, `RIGHT`, `BACK`
  - 사내 표준 레이어(`외형`, `CEN`, `DAS`, `DIM`, `주서`, `HATCH`, `각인`, `0`) 및 폰트(`malgun.ttf`) 자동 적용
  - AutoCAD 2004(`AC1018`) `.dxf` / 네이티브 `.dwg` + 다크 배경 고해상도 `_preview.png` 자동 출력
- **Sun / Winner A-시리즈 22종 캐비티 DB (`sun_winner_cavity_db.json`)**:
  - `T-8A` ~ `T-34A` 자동 판별 및 Datum-A 상단 기준면 `L.S.` 깊이 자동 산출
  - 비규격/경사드릴 포함 캐비티의 `(LS+0.5L)` 표기 유지
- **스마트 은선 필터링 (`--hidden-mode smart` 기본값)**:
  - 실제 발주도면 패턴을 반영해 취부 `HOLE`/`TAP` 측면 은선 제거
  - 캐비티는 인접 2개 직교 투상도, 경사드릴은 인접 1개 투상도, 일반 유로는 교차평면·근접도 기준 핵심 투상도에만 끊김 없는 연속 은선으로 표현
  - `--hidden-mode all` 및 `--show-opposite-hidden` 옵션으로 전체/반대편 은선 전환 가능
- **우상단 `(0,0)` 누진치수 + 자동 폰트 크기 통일**:
  - 영점(`0`) 및 블록 끝 치수 일자 정렬 유지
  - 좁은 간격 자동 패킹 및 필요 시 도면 전체 치수 글자 크기 동일 축소
- **취부 `HOLE`(관통/카운터보링) 및 `TAP` 지시선**:
  - 빨간 채움 화살표 + 지시선(`DIM`), 노란 문자(`주서`)로 `Ø18`/`Ø11`, `Ø9`, `M5`/`M10` 등 자동 표기
- **Creo 7.0 `.prt` 모델트리 밸브 코드 자동 연동**:
  - `.prt` 바이너리의 `names_table`, 3D 피처 바운딩박스, 캐비티 스케치명 및 `SCREW_SIZE` 파라미터를 자동 매칭해 작업지시서에 밸브 모델코드·세목 탭 규격 반영
- **투상도별 작업지시서 자동 배치**:
  - `LIMSCO-41088-TEMPLET` 양식 기준 배치(평면 우측, 정면 좌상단 초록 박스 자동 크기 조절, 저면 우측, 좌/우측면·배면 하단)
  - 미표기 플러그는 `M1~` 자동 번호 부여, 면별 포트/홀 좌표표 미적용
- **3D 음각 각인 투영**: 각 해당 면에 노랑 실선(`각인` 레이어)으로 자동 투영
- **멀티솔리드 어셈블리 STEP 자동 분리**: `_assy.stp` 입력 시 가장 큰 직육면체 외형의 매니폴드 본체 솔리드만 자동 추출

---

## 1. 사내 발주도면 실측 표준 (매핑 기준)
| 요소 | 레이어 | ACI 색상 | 선종류 | 비고 |
| --- | --- | --- | --- | --- |
| 외형선 | `외형` | `7` (흰/검) | `Continuous` | 블록 외곽, 홀 원/타원, 테이블 선 |
| 중심선 | `CEN` | `1` (빨강) | `CENTER` | 십자 중심선, 홀 축선, 코스메틱 |
| 은선 | `DAS` | `4` (하늘) | `DASHED` | 내부 유로, 단차, 118° 드릴 날끝, 경사드릴 |
| 치수선 | `DIM` | `3` (초록) | `Continuous` | 누진치수(`DIMORDINATE`), 취부 `HOLE`/`TAP` 지시선(빨강) |
| 주서/문자 | `주서` | `2` (노랑) | `Continuous` | 홀 ID, 작업지시서, 지시선 문자, 표제란 문자 |
| 해칭/단면 | `HATCH` | `5` (파랑) | `Continuous` | 단면 해칭 |
| 각인 | `각인` | `2` (노랑) | `Continuous` | 3D 음각 각인 투영 |
| 도곽/양식 | `0` | `7` (흰/검) | `Continuous` | 시트 테두리 |

- 기본 폰트: `malgun.ttf` (맑은 고딕)

---

## 2. Creo `dxf_export_limsco.pro` 적용 방법
1. 현재 사용 중인 `config.pro`(예: `C:\PTC\pro_stds\config.pro`)를 **`config.pro.bak`**으로 백업합니다.
2. `creo7_2d_export_config_snippet.pro` 안의 내용을 `config.pro` 맨 아래에 붙여넣습니다.
   - 한글 경로에서 Creo 7.0이 매핑 파일을 찾지 못하는 경우, `dxf_export_limsco.pro`를 `C:\PTC\pro_stds\Creo3\config\dxf_export_limsco.pro`로 복사한 뒤 스니펫의 ASCII 경로 주석을 해제하세요.
3. Creo를 재시작한 뒤 `.drw` 도면에서 **[파일 → 다른 이름으로 저장 → 내보내기 → DWG/DXF]** 하면 사내 표준 레이어(`외형`, `CEN`, `DAS`, `DIM`, `주서`, `HATCH`, `0`)와 선종류·폰트가 자동 적용됩니다.

---

## 3. 3D(`STEP`/`PRT`) → 2D AutoCAD(`DXF`/`DWG`) 자동 변환기 사용법

### 방법 A: 드래그 앤 드롭 (가장 간편)
Windows 탐색기에서 `.stp`, `.step`, `.prt` 파일을 **`3D_to_2D_변환.bat`** 아이콘 위로 끌어다 놓으면, 원본 파일과 같은 폴더에 아래 3개 파일이 자동 생성됩니다.
- `<모델명>_2D_DRAFT.dxf` (AutoCAD R2004 / AC1018 DXF)
- `<모델명>_2D_DRAFT.dwg` (AutoCAD LT 2015 `accoreconsole.exe` 자동 변환 네이티브 2004/AC1018 DWG)
- `<모델명>_2D_DRAFT_preview.png` (다크 배경 고해상도 2D 도면 미리보기)

### 방법 B: 명령줄(CLI) 실행
```powershell
& "C:\Users\choih\AppData\Local\Python\bin\python.exe" `
  "D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\step_to_2d_drawing.py" `
  "<입력.stp|.step|.prt>" `
  --title "NG10 B-POPPET Rev.2" `
  --dwg-no "LCD-CHS-26-410XX" `
  --material "AL6061-T6" `
  --author "최 헌 섭"
```

### CLI 옵션 전체 목록
| 옵션 | 기본값 | 설명 |
| --- | --- | --- |
| `input` | (필수) | 입력 3D 파일 (`.stp` / `.step` / `.prt` / `.prt.1`) |
| `--out-dir <경로>` | 입력 파일 폴더 | 출력 폴더 직접 지정 |
| `--title <문자열>` | 자동 | 표제란 품명 |
| `--dwg-no <문자열>` | 자동 | 표제란 도번 |
| `--material <문자열>` | `AL6061-T6` | 재질 |
| `--author <문자열>` | `최 헌 섭` | 작성자 |
| `--no-dwg` | `False` | DWG 변환 생략 (`.dxf` + `.png`만 생성) |
| `--no-preview` | `False` | PNG 미리보기 생성 생략 |
| `--force-creo` | `False` | `.prt` 입력 시 같은 폴더의 `.stp`가 있어도 Creo 7.0으로 STEP 강제 재추출 |
| `--template <경로>` | `LIMSCO-41088-TEMPLET.dxf` | 도면 템플릿 경로 (`.dxf`/`.dwg`) |
| `--no-template` | `False` | 템플릿 미사용 (자체 ISO 도곽 생성) |
| `--show-opposite-hidden` | `False` | 반대편 가공부 은선까지 모두 표시 (기본값은 제거) |
| `--hidden-mode {smart,all}` | `smart` | 내부 은선 표현 모드 (`smart`: 발주도면 기준 근접/중요부 선별, `all`: 전체 표시) |

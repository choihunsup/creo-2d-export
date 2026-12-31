# Creo 7.0 사내 표준 2D 내보내기 & 3D→2D 자동 변환기 가이드

이 저장소는 2026년 사내 발주도면의 실제 CAD 표준을 반영하여 구성한 **유압 매니폴드 3D(`STEP`/`PRT`) → 2D AutoCAD(`DXF`/`DWG`) 자동 변환 패키지**입니다.

> **참고**: 원본 `C:\PTC\pro_stds\` 및 `D:\최헌섭\최헌섭\최헌섭도면\` 파일은 일체 수정하지 않습니다.  
> **템플릿 안내**: 대용량 사내 도면 템플릿(`LIMSCO-41088-TEMPLET.dxf`, `LIMSCO-TEMPLET-CLEAN.dxf`)은 회사 로고·양식 포함으로 본 공개 저장소에서는 제외되어 있습니다. 로컬 실행 시 같은 폴더에 템플릿을 배치하거나 `--template <경로>` / `--no-template` 옵션을 사용하세요.

---

## 포함 파일
| 파일명 | 용도 |
| --- | --- |
| `step_to_2d_drawing.py` | 3D(`.stp`/`.step`/`.prt`) → 2D 6면 전개도 + 작업지시서 + 누진/직선/각도치수 + 지시선(`.dxf`, `.dwg`, `_preview.png`) 자동 생성기 |
| `sun_winner_cavity_db.json` | Sun / Winner A-시리즈 호환 22종 카트리지 밸브 캐비티 DB (`T-8A`~`T-34A`, Datum-A 기준 `L.S.` 규칙 및 2022~2026 별칭 포함) |
| `limsco_cavity_port_db.json` | 2022~2026년 발주도면 5개년(503 프로젝트 / 506 PRT / 93 STP / 83 DWG) 학습 통합 DB — 비-Sun 캐비티 25종, `PF1/8~PF1-1/2`, `PT1/8~PT1-1/2` 테이퍼 원뿔 규격, `M7 PLUG`, JIS 면 오링홈 16종(`P7~P38`) |
| `3D_to_2D_변환.bat` | 탐색기에서 `.stp`/`.step`/`.prt` 파일을 드래그&드롭해 즉시 실행하는 원클릭 배치 파일 |
| `dxf_export_limsco.pro` | Creo 7.0 → AutoCAD DXF/DWG 내보내기 시 사내 표준 레이어·선색·선종류·폰트 자동 매핑 파일 |
| `creo7_2d_export_config_snippet.pro` | Creo `config.pro` 하단에 추가할 권장 옵션 블록 (AutoCAD 2004/AC1018 포맷, 유니코드/MTEXT 등) |
| `skills/limsco-manifold-3d-design/SKILL.md` | Antigravity 전용 3D 매니폴드 설계 표준 스킬 |
| `skills/limsco-creo-2d-export/SKILL.md` | Antigravity 전용 3D→2D AutoCAD 자동 변환 표준 스킬 |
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
- **1SH10 (`A16927`) 전용 감지 · 방향 교정 · 직선치수**:
  - 동축 4단 시그니처(`Ø11.25` → `Ø10.0` → `Ø8.6` → `Ø6.0`) 자동 감지 및 실제 진입면 자동 교정
  - `Ø{core}X{THRU/L},A16927,PF1/4` 표준 표기(`(LS+0.5L)` 미부여), 미각인 시 포트명 `1SH10` 유지, 반대면 `PF1/4` 별도 표기
  - 진입면 → `Ø11.25` 시작 단차 직선치수(`DIMLINEAR`) 측면 투상도 자동 기입
- **경사가공(Oblique Drilling) 3유형 통합 해석 · 각도치수**:
  - 얕은 면 오링홈 진입(A-1), 외곽면 직접 진입 단독 경사포트(A-2), 캐비티/깊은 포트 내부 경사드릴(B) 자동 분류
  - 동일 규격 묶기·`편심` 표기 및 `add_angular_dim_3p` + 3D 외적 기반 진입면 표면 기준 예각 각도치수(`DIMANGULAR`) 자동 기입
- **2022~2026년 5개년 발주도면 통합 학습 DB (`limsco_cavity_port_db.json`) 및 비-Sun DB 대폭 확장**:
- **Sun / Winner A-시리즈 22종 자동 Sun 코드(`T-xxA`) 통일 & `LS` 기준 가공깊이 상시 표기**:
  - Winner 캐비티 코드(`11A-3`, `2A-3`, `10A-2`, `16A-2`, `21A-4`, `162A-2` 등)를 모두 **Sun 표준 표기(`T-11A`, `T-2A`, `T-10A`, `T-16A`, `T-21A`, `T-162A` 등)**로 자동 통일 표기
  - 모든 Sun / Winner 캐비티는 **Datum-A 기준 `L.S.` 가공깊이(`(LS)` 또는 `(LS+{깊이}L)`)를 항상 표기** (`0.35 mm` 이상 실측 스팟페이스 `LS+0.5L`·`LS+0.8L` 포함, 미실측 시 `default_ls_depth` 폴백)
  - `sun_winner_cavity_db.json` v1.1.0 (`163A-3_23-62`, `13A-2_21-82`, `5A-2_23_78`, `162A-2_23-78` 등 별칭 정규화 일반화)
  - 비-Sun 캐비티 **25종** 통합: `CAV-3C`, `CAV-3M`, `10W-2`, `NCS04-3/4`, `NCS047-2`, `NCS06-2/3/4`, `CAV02-2/3`, `CAV04-2/3/4`, `CAV06-2/4`, `CAV53-1`, `CAV68-1`, `1CE30`, `1CE90`, `DBDS30`, `FT287-2-14/38`, `ISO-7789-22-04-0-98`, `ISO-7789-33-01-0-98` (비-Sun 캐비티 `L.S.` 오부여 방지 + 외측 카운터보어 `(C.B)` 표기 보존)
  - 표준 `PF1/8~PF1-1/2` (`PF1-1/4`, `PF1-1/2` 실측 포함) + **`PT1/8~PT1-1/2` 테이퍼 원뿔(`semi_deg 1.4°~8.0°`, Creo 실측 `5.0°`) 전 규격 자동 감지** + `PF1/8·PF1/4·PF3/8(CBX_L)` 표기
  - 면 오링홈 자동 인식 **16종** 확장: `P7`, `P9`, `P10`, `P12`, `P14`, `P18`, `P22`, `P22A`, `P24`, `P26`, `P28`, `P30`, `P32`, `P34`, `P36`, `P38`
- **스마트 은선 필터링 (`--hidden-mode smart` 기본값)**:
  - 실제 발주도면 패턴을 반영해 취부 `HOLE`/`TAP` 측면 은선 제거
  - 캐비티는 인접 2개 직교 투상도, 경사드릴은 인접 1개 투상도, 일반 유로는 교차평면·근접도 기준 핵심 투상도에만 끊김 없는 연속 은선으로 표현
  - `--hidden-mode all` 및 `--show-opposite-hidden` 옵션으로 전체/반대편 은선 전환 가능
- **우상단 `(0,0)` 누진치수 + 자동 폰트 크기 통일**:
  - 영점(`0`) 및 블록 끝 치수 일자 정렬 유지
  - 좁은 간격 자동 패킹 및 필요 시 도면 전체 치수 글자 크기 동일 축소
- **취부 `HOLE`(관통/카운터보링) 및 `TAP` 지시선 전용 표기**:
  - 투상도 위 노랑 `HOLE`/`TAP` 주석 라벨을 생략하고, 빨간 채움 화살표 + 지시선(`DIM`), 노란 문자(`주서`)로 관경(`Ø18`/`Ø11`, `Ø8`) 또는 `TAP` 치수(`M5`/`M10` 등)만 표기 (작업지시서 박스의 수량/관통/깊이 정보는 유지)
- **`.prt` 피처 원본(미절단) 홀 깊이 & `118°` 드릴 날끝 은선 자동 보완**:
  - STEP 내부 절단 은선 길이가 아닌 `.prt` `#FeatDefs` 내 원본 툴 바디 BBox 및 `118°` 드릴 날끝 플래그를 읽어 실제 설계 깊이·관통(`THRU`) 여부를 진입면과 반대면 모두에 반영
  - 교차 유로에 의해 STEP에서 `118°` 원뿔 날끝이 잘린 블라인드 홀도 측면 은선(`DAS`)에 `118°` V자 드릴 날끝 및 중심선(`CEN`)을 자동 보완 표현
- **Creo 3D 주석(`#Notes`) 원위치 투영 & 포트명 우선순위 + 동축 반대면 가공 자동 출력**:
  - 포트명 우선순위: **PRT 3D 주석(`#Notes`) > 모델트리 피처명 > 3D 음각 각인(`font3d`) > 캐비티 파일명 / 자동 `M1..`** (시스템 자동 홀 콜아웃 노트 제외)
  - PRT 3D 주석을 해당 투상면 원위치에 그대로 투영하고 중복 라벨 미생성, 양면 관통 홀의 반대면에 각인이 없더라도 `PF`/`PT`/`M7 PLUG`/카운터보어가 있으면 작업지시서 자동 출력
- **양방향 `LAYOUT` 자동 스케일 & AutoCAD LT 2015 설치 글꼴 자동 검증·치환**:
  - 매니폴드 크기(소형·중형·대형)와 작업지시서·표제란 회피 공간에 맞춰 `tpl_scale (0.35~3.50)` 및 글자·간격·박스·지시선·`$LTSCALE`을 축소·확대 양방향으로 자동 조절
  - AutoCAD LT 2015 `Fonts`/`Support` 및 Windows 설치 글꼴만 사용하도록 `TEXTSTYLE` 및 인라인 `MTEXT` `\f` 글꼴을 자동 치환(`cadsg.shx`, `geg1`, `한컴돋움` 등 열기 경고 0건)
- **Creo 7.0 `.prt` 최신 자동 감지 · 캐시 재사용 · 자동 재시도 추출 · 모델트리 밸브 코드 연동**:
  - `.prt` 수정 시각이 기존 `.stp`보다 최신이면 기존 `.stp` 원본을 보존한 채 최신 캐시(`_latest.stp`) 재사용 또는 Creo 7.0에서 자동 추출(`0xC0000005` 시작 크래시 시 최대 2회 자동 재시도)
  - `.prt` 바이너리 `names_table` 다중 피처 헤더(`\xe2\x00\x18\xe5\xe2\x18\x18\x18\xe3`, `\xf1\xf7\x80\xe3\xe3`), 3D 피처 바운딩박스, 캐비티 스케치명 및 `SCREW_SIZE` 파라미터 자동 매칭
- **3D 음각 각인 투영 및 대칭 포트명 OCR 보정**:
  - 각 해당 면에 노랑 실선(`각인` 레이어)으로 자동 투영, `A3↔B3` 등 대칭 포트명 후보 보강
- **멀티솔리드 어셈블리 STEP 자동 분리**: `_assy.stp` 입력 시 가장 큰 직육면체 외형의 매니폴드 본체 솔리드만 자동 추출

---

## 1. 사내 발주도면 실측 표준 (매핑 기준)
| 요소 | 레이어 | ACI 색상 | 선종류 | 비고 |
| --- | --- | --- | --- | --- |
| 외형선 | `외형` | `7` (흰/검) | `Continuous` | 블록 외곽, 홀 원/타원, 테이블 선 |
| 중심선 | `CEN` | `1` (빨강) | `CENTER` | 십자 중심선, 홀 축선, 코스메틱 |
| 은선 | `DAS` | `4` (하늘) | `DASHED` | 내부 유로, 단차, 118° 드릴 날끝, 경사드릴 |
| 치수선 | `DIM` | `3` (초록) | `Continuous` | 누진치수(`DIMORDINATE`), 직선/각도치수, 지시선(빨강) |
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

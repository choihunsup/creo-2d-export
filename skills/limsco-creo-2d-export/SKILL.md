---
name: limsco-creo-2d-export
description: Creo 7.0 3D 매니폴드(.prt/.stp/.step)를 LIMSCO 사내 표준 2D AutoCAD 2004(.dxf/.dwg) 도면 및 미리보기 PNG로 자동 변환·검증·유지보수하는 스킬. 3D→2D 도면 변환, 작업지시서·누진치수·은선·3D 주석·글꼴·레이아웃 스케일 수정 시 사용.
---

# LIMSCO 3D → 2D AutoCAD 자동 변환 표준 스킬

이 스킬은 Creo 7.0 3D 매니폴드(`.prt`/`.stp`/`.step`)를 LIMSCO 사내 표준 2D AutoCAD 2004 도면(`.dxf`/`.dwg`)과 미리보기(`_preview.png`)로 자동 변환하고 유지보수할 때 준수해야 하는 규칙과 절차입니다.

## 1. 변환기 위치 및 실행 방법
- **메인 스크립트**: `D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\step_to_2d_drawing.py`
- **원클릭 배치 파일**: `D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\3D_to_2D_변환.bat`
- **기본 템플릿**: `D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\LIMSCO-41088-TEMPLET.dxf` *(사내 양식 포함으로 공개 GitHub 저장소에서는 제외)*
- **표준 DB**:
  - `sun_winner_cavity_db.json` (Sun/Winner A-시리즈 22종)
  - `limsco_cavity_port_db.json` (비-Sun 캐비티 25종, PF/PT/M7, JIS O-ring 16종)
- **CLI 실행 예시**:
  ```powershell
  python "D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\step_to_2d_drawing.py" "<입력.prt|.stp|.step>"
  ```
- **주요 옵션**:
  - `--out-dir <경로>`: 출력 폴더 지정 (기본: 입력 파일 폴더)
  - `--force-creo`: 기존 `.stp`가 있어도 Creo 7.0으로 STEP 강제 재추출
  - `--hidden-mode {smart,all}`: 은선 필터 모드 (기본: `smart`)
  - `--show-opposite-hidden`: 반대편 가공부 은선까지 모두 표시
  - `--no-dwg` / `--no-preview`: DWG 또는 PNG 생성 생략
  - `--template <경로>` / `--no-template`: 사용자 템플릿 지정 또는 자체 도곽 사용

## 2. 사내 2D 변환 필수 표준 규칙
1. **AutoCAD 저장 포맷**: 항상 **AutoCAD 2004 버전(AC1018)** `.dxf`/`.dwg`로 저장합니다.
2. **제3각법 6면 전개 & 스마트 은선 + `118°` 드릴 날끝 보완**:
   - 기본 `--hidden-mode smart`: 반대편 단순 은선은 제거하고, 각 투상도 기준 근접·중요 가공부(캐비티 인접 2뷰, 경사드릴 인접 1뷰 등)만 선별해 끊김 없이 표현합니다.
   - 가공부 중첩 절단은 **외곽선을 제외하고 가공부끼리만** 트림합니다.
   - **블라인드 홀 `118°` 드릴 날끝 은선 자동 보완**: 교차 유로와의 불리언 연산으로 STEP에서 `118°` 원뿔 날끝이 잘려 평면 끝단만 남은 블라인드 홀도 `.prt` 원본 BBox(`has_118=True`)를 우선 참조해 코어 연장선·`118°` V자 드릴 날끝 은선(`DAS`) 및 중심선(`CEN`)을 자동 보완합니다.
3. **홀 가공 깊이 기준**:
   - STEP 내부 절단 은선 길이가 아니라 **Creo `.prt` `#FeatDefs` 내 피처 원본(미절단) BBox 깊이**를 우선 반영합니다.
   - `118°` 드릴 블라인드 홀은 날끝 기준 정수와 어깨 기준 정수를 자동 판별하며, 관통 홀은 `THRU`로 표기합니다.
4. **포트명 우선순위 & 3D 주석(`#Notes`) 원위치 투영**:
   - 우선순위: **PRT 3D 주석(`#Notes`) > 모델트리 피처명 > 3D 음각 각인(`font3d`) > 캐비티 파일명 / 자동 `M1, M2...`**
   - `.prt`에 기입된 3D 주석(`Note_1`, `Note_2`, ...)은 2D 투상면 **원위치 그대로** 노랑 `MTEXT`로 투영하며, 이미 주석이 투영된 홀에는 2D 자동 라벨을 중복 부여하지 않습니다.
   - 시스템 자동 홀 콜아웃 노트(`Note_0`: `SCREW_SIZE`, `THREAD_SERIES`, `DRILL (` 등)는 반드시 제외합니다.
5. **동축 반대면 가공 자동 감지·출력**:
   - 양면 관통 홀에서 반대면에 3D 음각 각인이 없더라도 `PF`/`PT`/`M7 PLUG`/카운터보어 가공이 감지되면 반대면 작업지시서 및 라벨을 자동 출력합니다.
   - 반대면에 주석·각인·반대면 모델트리명이 없는 가공 포트는 진입면명 대신 별도 `M#` 번호를 부여합니다.
6. **`HOLE` 및 `TAP` 표기 규칙**:
   - 취부 홀(`HOLE`/`TAP`)은 `M#` 번호로 표기하지 않습니다.
   - **투상도 위 노랑 `HOLE`/`TAP` 주석 라벨을 출력하지 않고**, 빨강 지시선에 관경(`Ø8`, 카운터보링 `Ø18`+`Ø11`) 또는 `TAP` 치수(`M10` 등)만 기입합니다. (작업지시서 박스의 `2-HOLE : Ø8XTHRU` 등 수량/관통/깊이 정보는 유지.)
7. **작업지시서 배치 및 색상**:
   - 레이어 `주서`, 노랑색(`color=2`) 문자.
   - 위치: **평면(우측)**, **정면(좌상단 녹색 박스, 글자가 박스를 벗어나지 않게 자동 크기 조절)**, **저면(우측)**, **좌측면·우측면·배면(하단)**.
   - 면별 포트·홀 좌표표는 생성하지 않습니다.
8. **캐비티 · 1SH10 · 경사가공 표기**:
   - **Sun / Winner A-시리즈 22종**: 항상 **Sun 코드(`T-xxA`)**로 통일하고 **Datum-A 기준 `L.S.` 깊이(`(LS)` 또는 `(LS+{깊이}L)`)**를 항상 표기합니다.
   - **`1SH10` (`A16927`)**: `Ø{core}X{THRU/L},A16927,PF1/4` (`L.S.` 미부여) + 시작 단차 직선치수(`DIMLINEAR`).
   - **경사가공**: A-1(오링홈), A-2(단독 외면), B(캐비티 내부) 자동 분류 + 예각 각도치수(`DIMANGULAR`).
9. **누진치수 정렬**:
   - 각 투상도 **우상단 `(0, 0)` 영점 무조건 일자 정렬**, 치수선 연장선은 해당 가공 중심선까지 연결.
   - 밀착 패킹 및 과밀 시 투상도 중심 기점 반대편(X→하단, Y→좌측) 분할, 필요 시 도면 전체 동일 크기로 치수 글자 크기 축소.
10. **양방향 `LAYOUT` 자동 스케일**:
    - 매니폴드 크기(소형·중형·대형)와 작업지시서·표제란 회피 공간에 맞춰 `tpl_scale (0.35 ~ 3.50)`을 축소·확대 양방향으로 자동 조절합니다.
    - 투상도 간격, 작업지시서 글자·박스, 주석·라벨, 누진치수, 지시선, `$LTSCALE`을 모두 비례 연동합니다.
11. **AutoCAD LT 2015 설치 글꼴 자동 검증·치환**:
    - `C:\Program Files\Autodesk\AutoCAD LT 2015\Fonts`, `Support`, `%APPDATA%\Autodesk\AutoCAD LT 2015\*\*\Support` 및 Windows 설치 글꼴만 사용합니다.
    - 템플릿·인라인 `MTEXT`에 미설치 글꼴(`cadsg.shx`, `geg1`, `한컴돋움`, `\f??` 등)이 있으면 `romans.shx` / `whgtxt.shx` / `malgun.ttf`(`Malgun Gothic`)로 자동 치환합니다.

## 3. 원본 보호 및 수정 후 검증 절차
- `D:\최헌섭\최헌섭\최헌섭도면\`, `C:\PTC\pro_stds\` 원본은 절대 수정하지 않습니다(회귀 테스트는 `--out-dir`로 scratch 폴더 지정).
- 변환기(`step_to_2d_drawing.py`) 수정 후 반드시 수행할 검증:
  1. 대상 `.prt`/`.stp` 및 기준 도면(`chs-26-41017.prt.2`, `chs-26-41015-test.prt.3`, `dd-motor_counter.prt.3`) 회귀 테스트.
  2. 생성된 `_preview.png`를 직접 열어 6면 전개·주석 위치·녹색 박스·누진치수·표제란 겹침 여부를 육안 확인.
  3. `accoreconsole.exe`로 생성 `.dwg`를 열어 글꼴 대체·미설치 글꼴 경고 **0건** 확인.

## 4. 규칙 업데이트 지침
- 대화 중 2D 변환 규칙이나 스크립트(`step_to_2d_drawing.py`) 수정이 확정되면, 사용자 확인 후 본 파일(`C:\Users\choih\.gemini\config\skills\limsco-creo-2d-export\SKILL.md`) 및 GitHub 저장소 `choihunsup/creo-2d-export`의 `skills/limsco-creo-2d-export/SKILL.md`를 함께 동기화할지 먼저 안내합니다.

@echo off
title LIMSCO 3D to 2D AutoCAD

set "PY=C:\Users\choih\AppData\Local\Python\bin\python.exe"
set "SCRIPT=%~dp0step_to_2d_drawing.py"
set "PYTHONIOENCODING=cp949:replace"

if "%~1"=="" (
  echo.
  echo ============================================================
  echo   LIMSCO 3D^(STEP/PRT^) to 2D AutoCAD^(DXF/DWG^) 자동 변환기
  echo ============================================================
  echo.
  echo   사용법: .stp / .step / .prt 파일을 이 배치 아이콘 위로
  echo           드래그 앤 드롭 하세요.
  echo.
  pause
  exit /b 1
)

echo.
echo [변환 시작] %~1
echo.
"%PY%" "%SCRIPT%" "%~1"
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
  echo [완료] DXF / DWG / 미리보기 PNG 가 원본 파일 폴더에 생성되었습니다.
) else (
  echo [오류] 변환 중 문제가 발생했습니다. ^(코드: %RC%^)
)
echo.
pause
exit /b %RC%

!===============================================================================
! Creo 7.0 config.pro 추가 권장 블록 (사내 표준 2D DXF/DWG 내보내기 최적화)
! 기존 C:\PTC\pro_stds\config.pro 를 반드시 백업(.bak)한 뒤 맨 아래에 붙여넣기 하세요.
!===============================================================================

! [1] 매핑 파일 지정 (한글 경로에서 로드 오류가 나면 아래 ASCII 경로로 복사 후 사용)
intf2d_out_dxf_mapping_file D:\최헌섭\최헌섭\최헌섭\업무\제미나이\creo_2d_export\dxf_export_limsco.pro
! (ASCII 경로 대안 예시)
! intf2d_out_dxf_mapping_file C:\PTC\pro_stds\Creo3\config\dxf_export_limsco.pro

! [2] 내보내기 버전 (AutoCAD 2004 / AC1018 고정: 사내 호환성 최적화)
dxf_export_format 2004
dwg_export_format 2004

! [3] 뷰 스케일 및 문자 내보내기
dxf_out_scale_views yes
dxf_out_drawing_scale yes
dxf_out_stroke_text none
dxf_out_comments no

! [4] AutoCAD 호환 엔티티 출력
intf2d_out_blanked_layers no
intf2d_out_acad_mtext yes
intf2d_out_acad_ellipses yes
intf2d_out_acad_unicode yes
intf2d_out_line_width yes
intf2d_out_pnt_ent no

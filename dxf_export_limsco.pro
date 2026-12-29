!===============================================================================
! LIMSCO 사내 표준 Creo 7.0 DXF / DWG 내보내기 매핑 파일 (dxf_export_limsco.pro)
! 기준 도면 실측: LCD-CHS-26-41022, 41017, 41001, 41014 (2026년 발주도면 4건)
! 작성일: 2026-12-28
! 주의: 원본 C:\PTC\pro_stds\Creo3\config\dxf_export.pro 는 변경하지 않음.
!       config.pro 에 intf2d_out_dxf_mapping_file 로 본 파일을 지정하세요.
!===============================================================================

!-------------------------------------------------------------------------------
! 1. 색상 매핑 (Creo 시스템 색상 -> AutoCAD ACI 색상 번호)
!   7=흰/검(외형), 4=하늘(은선), 1=빨강(중심선/기준), 2=노랑(주서), 3=초록(치수), 5=파랑(해칭)
!-------------------------------------------------------------------------------
map_color       BACKGROUND_COLOR          7
map_color       GEOMETRY_COLOR            7
map_color       CURVE_COLOR               7
map_color       SHEETMETAL_COLOR          7
map_color       EDGE_HIGHLIGHT_COLOR      7
map_color       VOLUME_COLOR              7
map_color       PRESEL_HIGHLIGHT_COLOR    7
map_color       SELECTED_COLOR            7
map_color       SECONDARY_SELECTED_COLOR  7
map_color       PREVIEW_GEOM_COLOR        7
map_color       SECONDARY_PREVIEW_COLOR   7
map_color       HIDDEN_COLOR              4
map_color       DATUM_COLOR               1
map_color       QUILT_COLOR               1
map_color       HIGHLIGHT_COLOR           1
map_color       LETTER_COLOR              2
map_color       DIMMED_COLOR              3
map_color       SECTION_COLOR             5

!-------------------------------------------------------------------------------
! 2. 레이어 매핑 (Creo DXF 엔티티 그룹 -> 사내 AutoCAD 발주도면 레이어명)
!   외형(7, Continuous) / CEN(1, CENTER) / DAS(4, DASHED) / DIM(3) / 주서(2) / HATCH(5) / 0(도곽)
!-------------------------------------------------------------------------------
map_layer       DXF_CONTINUOUS_LINE       외형
map_layer       DXF_AXIS                  CEN
map_layer       DXF_COSMETIC              CEN
map_layer       DXF_HIDDEN_LINE           DAS
map_layer       DXF_DIMENSION             DIM
map_layer       DXF_BALLOON               DIM
map_layer       DXF_TEXT                  주서
map_layer       DXF_HATCHING              HATCH
map_layer       DXF_TABLE                 외형
map_layer       DXF_FORMAT                0

!-------------------------------------------------------------------------------
! 3. 선종류 매핑 (Creo 폰트 선종류 -> AutoCAD 표준 Linetype)
!-------------------------------------------------------------------------------
map_line_style  solidfont                 CONTINUOUS
map_line_style  dashfont                  DASHED
map_line_style  dashfont_s_s              DASHED
map_line_style  ctrlfont                  CENTER
map_line_style  ctrlfont_s_l              CENTER
map_line_style  ctrlfont_s_s              CENTER
map_line_style  ctrlfont_l_l              CENTER
map_line_style  ctrlfont_mid_l            CENTER
map_line_style  phantomfont               PHANTOM
map_line_style  phantomfont_s_s           PHANTOM
map_line_style  dotfont                   DOT
map_line_style  bylayerfont               bylayer

!-------------------------------------------------------------------------------
! 4. 폰트 매핑 (Creo 폰트 -> AutoCAD TrueType / SHX)
!   사내 발주도면 Standard 스타일 실측 폰트: malgun.ttf (맑은 고딕)
!-------------------------------------------------------------------------------
map_font        malgun                    malgun.ttf
map_font        나눔고딕                   malgun.ttf
map_font        font                      malgun.ttf
map_font        filled                    malgun.ttf
map_font        isofont                   isocp.shx
map_font        cal_alf                   romans.shx

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LIMSCO 3D (STEP / PRT) -> 2D AutoCAD (DXF / DWG / PNG) 초안 자동 변환기

기능:
  1. 멀티솔리드 어셈블리 STEP(_assy.stp)에서 메인 매니폴드 블록 솔리드 자동 분리
  2. 블록 외형(W×H×D) 정규화 및 원통·원뿔(118° 드릴 팁) 전수 B-Rep 추출
  3. 분할 반원통 자동 병합 + 동축 피처 그룹핑 + 표준 규격 자동 판별
     (10W-2, PF 1/8~1/2 WASHER, P12 O-RING, M6/M8, 경사드릴 등)
  4. 사내 표준 레이어(외형/CEN/DAS/DIM/주서/HATCH/0)·선색·선종류·폰트(malgun.ttf) 적용
  5. 제3각법 6면 전개도(외형선/은선/중심선/치수/홀 ID) + 면별 가공 리스트 + 홀 좌표표 + 표제란 생성
  6. AutoCAD LT 2015 accoreconsole.exe 자동 호출로 네이티브 DWG(2004/AC1018) 변환 (ASCII 스테이징)
  7. 고해상도 다크 CAD 미리보기 PNG 자동 생성

사용 예:
  python step_to_2d_drawing.py model.stp
  python step_to_2d_drawing.py model.stp --title "NG10 B-POPPET" --dwg-no "LCD-CHS-26-410XX" --material "AL6061-T6"
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import time
import winreg
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import ezdxf
from ezdxf import units
from ezdxf.enums import TextEntityAlignment
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# 기본 도구 경로
ACCORE_CANDIDATES = [
    r"C:\Program Files\Autodesk\AutoCAD LT 2015\accoreconsole.exe",
    r"C:\Program Files\Autodesk\DWG TrueView 2023 - English\accoreconsole.exe",
]
CREO_BAT = r"C:\PTC\Creo7.0\Creo 7.0.6.0\Parametric\bin\parametric.bat"
TEMPLATE_PRT = r"C:\PTC\pro_stds\Creo3\start\part.prt.14"
STAGE_DWG = Path(r"C:\Users\choih\.gemini\antigravity\scratch\_dxf2dwg_stage")
STAGE_PRT = Path(r"C:\Users\choih\.gemini\antigravity\scratch\_prt2stp_stage")
DEFAULT_TEMPLATE_DXF = Path(__file__).resolve().parent / "LIMSCO-41088-TEMPLET.dxf"
WIN_MALGUN = r"C:\Windows\Fonts\malgun.ttf"
WIN_MALGUN_BD = r"C:\Windows\Fonts\malgunbd.ttf"
WIN_ARIAL = r"C:\Windows\Fonts\arial.ttf"

# LCD-CHS-26-41088.dwg 실측 기준 좌표 (LAYOUT pos=(30322.97, 17093.15), scale = 1.7700)
TPL_SHEET = {"x0": 30815.82, "x1": 31694.26, "y0": 16759.79, "y1": 17380.98}
TPL_INNER = {"x0": 30838.0,  "x1": 31672.0,  "y0": 16780.0,  "y1": 17360.0}
TPL_VIEW_ZONE = {"x0": 30860.0, "x1": 31660.0, "y0": 16820.0, "y1": 17330.0}
TPL_TITLE_BLOCK = {"x0": 31375.0, "y1": 16895.0}  # 표제란 좌상단 회피 경계
TPL_TITLE_CELLS = {
    "grp_name":  (31525.42, 16870.79, 6.24),
    "part_name": (31502.25, 16849.33, 6.50),
    "dwg_no":    (31522.43, 16831.00, 7.40),
    "material":  (31639.42, 16843.30, 4.63),
    "author":    (31433.70, 16813.50, 5.66),
    "date":      (31473.09, 16813.50, 5.14),
}
OPPOSITE_FACE = {
    "TOP": "BOTTOM",
    "BOTTOM": "TOP",
    "LEFT": "RIGHT",
    "RIGHT": "LEFT",
    "FRONT": "BACK",
    "BACK": "FRONT",
}

# 매니폴드 로컬 오른손 좌표계 (u, v, w) 기준 6면 외향 단위법선 (det = +1)
VIEW_OUT_NORMAL = {
    "FRONT":  np.array([0.0,  0.0, -1.0]),
    "BACK":   np.array([0.0,  0.0,  1.0]),
    "TOP":    np.array([0.0, -1.0,  0.0]),
    "BOTTOM": np.array([0.0,  1.0,  0.0]),
    "LEFT":   np.array([-1.0, 0.0,  0.0]),
    "RIGHT":  np.array([1.0,  0.0,  0.0]),
}

# 사내 발주도면 실측 레이어 표준 (ACI, Linetype)
LAYER_SPECS = [
    ("0",     7, "CONTINUOUS"),
    ("외형",   7, "CONTINUOUS"),
    ("CEN",   1, "CENTER"),
    ("DAS",   4, "DASHED"),
    ("DIM",   3, "CONTINUOUS"),
    ("주서",   2, "CONTINUOUS"),
    ("각인",   2, "CONTINUOUS"),
    ("HATCH", 5, "CONTINUOUS"),
]

# PNG 미리보기 색상 매핑 (다크 CAD 테마)
ACI_RGB = {
    1: (255,  92,  92),
    2: (253, 224,  71),
    3: ( 74, 222, 128),
    4: ( 56, 189, 248),
    5: ( 96, 165, 250),
    7: (238, 242, 248),
}


@dataclass
class CylSeg:
    p0: np.ndarray  # (u, v, w) mm
    p1: np.ndarray  # (u, v, w) mm
    axis: np.ndarray  # unit vector (u, v, w)
    r: float
    face_hint: str = ""
    cones: List[np.ndarray] = field(default_factory=list)  # 118° 날끝 정점들

    @property
    def dia(self) -> float:
        return 2.0 * self.r

    @property
    def length(self) -> float:
        return float(np.linalg.norm(self.p1 - self.p0))

    @property
    def is_oblique(self) -> bool:
        return float(np.max(np.abs(self.axis))) < 0.99


@dataclass
class ConeSeg:
    p0: np.ndarray    # (u, v, w) 작은/시작 단 중심
    p1: np.ndarray    # (u, v, w) 큰/끝 단 중심
    r0: float
    r1: float
    axis: np.ndarray  # unit vector (u, v, w)
    semi_deg: float = 59.0


@dataclass
class TorusSeg:
    center: np.ndarray
    axis: np.ndarray
    r_min: float
    r_max: float
    t0: float
    t1: float


@dataclass
class FaceExtraEdge:
    face: str
    kind: str  # 'LINE' | 'CIRCLE'
    p0: Optional[np.ndarray] = None
    p1: Optional[np.ndarray] = None
    center: Optional[np.ndarray] = None
    r: float = 0.0


@dataclass
class EngravingStroke:
    face: str
    p0: np.ndarray
    p1: np.ndarray


@dataclass
class BRepEdge:
    ec_id: int
    kind: str  # "LINE" | "CIRCLE" | "BSPLINE"
    p0: np.ndarray
    p1: np.ndarray
    center: Optional[np.ndarray] = None
    axis: Optional[np.ndarray] = None
    r: float = 0.0
    same_sense: bool = True
    poly_pts: Optional[List[np.ndarray]] = None


@dataclass
class BRepLoop:
    is_outer: bool
    edges: List[BRepEdge]


@dataclass
class BRepFace:
    fid: int
    surf_type: str  # PLANE / CYLINDRICAL_SURFACE / CONICAL_SURFACE / TOROIDAL_SURFACE / ...
    normal: Optional[np.ndarray]  # PLANE 외향 법선 (face same_sense 반영)
    loops: List[BRepLoop]
    bbox_min: np.ndarray
    bbox_max: np.ndarray
    is_engraving_bottom: bool = False
    is_engraving_sidewall: bool = False
    eng_face: str = ""


@dataclass
class FeatureGroup:
    fid: str
    entry_face: str          # TOP/BOTTOM/LEFT/RIGHT/FRONT/BACK/INTERNAL
    axis: np.ndarray
    anchor: np.ndarray       # 진입면 중심 또는 내부 시작점 (u,v,w)
    segs: List[CylSeg] = field(default_factory=list)
    cones: List[np.ndarray] = field(default_factory=list)
    thru: bool = False
    bottom_oring: bool = False
    open_faces: set = field(default_factory=set)
    spec_label: str = ""
    note: str = ""
    port_name: str = ""
    cavity_file: str = ""
    is_engraved: bool = False
    is_cavity: bool = False
    is_mounting: bool = False
    mount_kind: str = ""  # "HOLE" | "TAP" | ""
    model_tree_name: str = ""
    annotation_name: str = ""
    work_spec: str = ""
    is_1sh10: bool = False
    sh10_start_depth: float = 0.0
    oblique_entry_face: str = ""
    oblique_angle_deg: float = 0.0
    oblique_depth: float = 0.0
    oblique_eccentric: bool = False
    oblique_face_pt: Optional[np.ndarray] = None
    linked_obliques: List["FeatureGroup"] = field(default_factory=list)
    parent_group: Optional["FeatureGroup"] = None


# =============================================================================
# 1. STEP B-Rep 파싱 & 멀티솔리드 매니폴드 자동 분리
# =============================================================================
def parse_step_entities(stp_path: Path) -> Dict[int, str]:
    txt = stp_path.read_text(encoding="utf-8", errors="ignore")
    if "DATA;" not in txt:
        raise ValueError(f"유효한 STEP DATA 섹션이 없습니다: {stp_path}")
    body = txt[txt.index("DATA;") + 5 : txt.rindex("ENDSEC;")]
    ents: Dict[int, str] = {}
    for m in re.finditer(r"#(\d+)\s*=\s*([^;]+);", body, re.S):
        ents[int(m.group(1))] = re.sub(r"\s+", " ", m.group(2).strip())
    return ents


def _parse_xyz(val: str) -> Optional[np.ndarray]:
    m = re.search(r"\(\s*([-0-9.E+e]+)\s*,\s*([-0-9.E+e]+)\s*,\s*([-0-9.E+e]+)\s*\)", val)
    if not m:
        return None
    return np.array([float(m.group(1)), float(m.group(2)), float(m.group(3))], dtype=np.float64)


def _refs(val: str) -> List[int]:
    return [int(x) for x in re.findall(r"#(\d+)", val)]


def _collect_solid_faces(solid_id: int, ents: Dict[int, str]) -> List[int]:
    """MANIFOLD_SOLID_BREP 에서 도달 가능한 ADVANCED_FACE ID 집합 추출."""
    faces: List[int] = []
    seen = set()
    stack = [solid_id]
    while stack:
        cur = stack.pop()
        if cur in seen or cur not in ents:
            continue
        seen.add(cur)
        val = ents[cur]
        if re.match(r"^ADVANCED_FACE\s*\(", val):
            faces.append(cur)
            continue
        for r in _refs(val):
            if r not in seen:
                stack.append(r)
    return faces


def parse_manifold_step(stp_path: Path) -> Tuple[Tuple[float, float, float], List[CylSeg], Dict]:
    """STEP 파일에서 메인 매니폴드 블록 치수 (W, H, D)와 병합된 원통/원뿔 목록을 반환."""
    ents = parse_step_entities(stp_path)

    # 기본 지오메트리 사전 캐시
    cpts: Dict[int, np.ndarray] = {}
    dirs: Dict[int, np.ndarray] = {}
    vpts: Dict[int, int] = {}
    edges: Dict[int, Tuple[int, int]] = {}
    oedges: Dict[int, int] = {}
    loops: Dict[int, List[int]] = {}
    bounds: Dict[int, int] = {}
    a2p: Dict[int, Tuple[int, int]] = {}

    for eid, val in ents.items():
        if re.match(r"^CARTESIAN_POINT\s*\(", val):
            p = _parse_xyz(val)
            if p is not None:
                cpts[eid] = p
        elif re.match(r"^DIRECTION\s*\(", val):
            d = _parse_xyz(val)
            if d is not None:
                n = np.linalg.norm(d)
                dirs[eid] = d / n if n > 1e-12 else np.array([0.0, 0.0, 1.0])
        elif re.match(r"^VERTEX_POINT\s*\(", val):
            r = _refs(val)
            if r:
                vpts[eid] = r[0]
        elif re.match(r"^EDGE_CURVE\s*\(", val):
            r = _refs(val)
            if len(r) >= 2:
                edges[eid] = (r[0], r[1])
        elif re.match(r"^ORIENTED_EDGE\s*\(", val):
            r = _refs(val)
            if r:
                oedges[eid] = r[-1]
        elif re.match(r"^EDGE_LOOP\s*\(", val):
            loops[eid] = _refs(val)
        elif re.match(r"^(FACE_OUTER_BOUND|FACE_BOUND)\s*\(", val):
            r = _refs(val)
            if r:
                bounds[eid] = r[0]
        elif re.match(r"^AXIS2_PLACEMENT_3D\s*\(", val):
            r = _refs(val)
            if len(r) >= 2:
                a2p[eid] = (r[0], r[1])

    def face_info(fid: int) -> Tuple[int, List[np.ndarray]]:
        r = _refs(ents[fid])
        surf_id = r[-1]
        pts: List[np.ndarray] = []
        for bid in r[:-1]:
            lid = bounds.get(bid)
            if not lid:
                continue
            for oe in loops.get(lid, []):
                ec = oedges.get(oe)
                if ec in edges:
                    for vp in edges[ec]:
                        pid = vpts.get(vp)
                        if pid in cpts:
                            pts.append(cpts[pid])
        return surf_id, pts

    # 솔리드별 스캔 -> 어셈블리 STEP에서 매니폴드 본체 솔리드 자동 선택
    solid_ids = [eid for eid, v in ents.items() if re.match(r"^MANIFOLD_SOLID_BREP\s*\(", v)]
    best_solid = None
    best_score = -1.0
    best_faces: List[int] = []
    best_bbox = None

    if not solid_ids:
        # fallback: 전체 ADVANCED_FACE
        all_f = [eid for eid, v in ents.items() if re.match(r"^ADVANCED_FACE\s*\(", v)]
        solid_ids = [-1]
        cand_map = {-1: all_f}
    else:
        cand_map = {sid: _collect_solid_faces(sid, ents) for sid in solid_ids}

    for sid, fids in cand_map.items():
        if not fids:
            continue
        fpts_all = []
        n_plane = 0
        n_cyl = 0
        for fid in fids:
            surf_id, pts = face_info(fid)
            sval = ents.get(surf_id, "")
            if re.match(r"^PLANE\s*\(", sval):
                n_plane += 1
            elif re.match(r"^CYLINDRICAL_SURFACE\s*\(", sval):
                n_cyl += 1
            fpts_all.extend(pts)
        if not fpts_all:
            continue
        arr = np.vstack(fpts_all)
        mn, mx = arr.min(axis=0), arr.max(axis=0)
        sz = mx - mn
        vol = float(sz[0] * sz[1] * sz[2])
        # 매니폴드 블록은 보통 6개 이상의 외곽 평면과 큰 체적, 그리고 다수의 홀 실린더를 가짐
        score = vol * (1.0 if n_plane >= 6 else 0.1) * (1.0 + min(n_cyl, 50) * 0.02)
        if score > best_score:
            best_score = score
            best_solid = sid
            best_faces = fids
            best_bbox = (mn, mx)

    if best_bbox is None:
        raise ValueError(f"솔리드 형상을 추출하지 못했습니다: {stp_path}")

    mn, mx = best_bbox
    W, H, D = float(mx[0] - mn[0]), float(mx[1] - mn[1]), float(mx[2] - mn[2])

    # 월드 오른손 (x, y, z) -> 매니폴드 오른손 로컬 (u, v, w) (det = +1)
    #   u = x - x_min  (+X: LEFT=0 -> RIGHT=W)
    #   v = y_max - y  (-Y: TOP=0  -> BOTTOM=H)
    #   w = z_max - z  (-Z: FRONT(+Z)=0 -> BACK(-Z)=D)
    def to_uvw(p: np.ndarray) -> np.ndarray:
        return np.array([p[0] - mn[0], mx[1] - p[1], mx[2] - p[2]], dtype=np.float64)

    def dir_to_uvw(d: np.ndarray) -> np.ndarray:
        v = np.array([d[0], -d[1], -d[2]], dtype=np.float64)
        n = np.linalg.norm(v)
        return v / n if n > 1e-12 else v

    # 원통면 / 원뿔면(전체 각도) / 토러스 / 외면 가공 엣지 / 각인 수집
    raw_cyls: List[CylSeg] = []
    raw_cones: List[Tuple[np.ndarray, np.ndarray, np.ndarray, float]] = []  # 118° 날끝 그룹 판정용
    cone_segs_raw: List[ConeSeg] = []
    torus_segs: List[TorusSeg] = []
    face_extra_edges: List[FaceExtraEdge] = []
    engravings: List[EngravingStroke] = []
    outer_circle_seen = set()

    def face_edges_list(fid: int) -> Tuple[int, List[Tuple[int, int, int]], List[np.ndarray]]:
        r = _refs(ents[fid])
        surf_id = r[-1]
        ec_list: List[Tuple[int, int, int]] = []
        pts_out: List[np.ndarray] = []
        for bid in r[:-1]:
            lid = bounds.get(bid)
            if not lid:
                continue
            for oe in loops.get(lid, []):
                ec = oedges.get(oe)
                if ec in edges:
                    er = _refs(ents[ec])
                    if len(er) >= 3:
                        v0, v1, cid = er[0], er[1], er[2]
                        ec_list.append((v0, v1, cid))
                        for vp in (v0, v1):
                            pid = vpts.get(vp)
                            if pid in cpts:
                                pts_out.append(cpts[pid])
        return surf_id, ec_list, pts_out

    def _edge_polyline_uvw(v0: int, v1: int, cid: int) -> List[Tuple[np.ndarray, np.ndarray]]:
        cval = ents.get(cid, "")
        p0_raw = cpts.get(vpts.get(v0, -1))
        p1_raw = cpts.get(vpts.get(v1, -1))
        if re.match(r"^LINE\s*\(", cval):
            if p0_raw is not None and p1_raw is not None:
                a, b = to_uvw(p0_raw), to_uvw(p1_raw)
                if float(np.linalg.norm(b - a)) > 0.03:
                    return [(a, b)]
        elif re.match(r"^CIRCLE\s*\(", cval):
            m = re.search(r"#(\d+)\s*,\s*([-0-9.E+e]+)\s*\)", cval)
            if m and int(m.group(1)) in a2p:
                pid_c, did_c = a2p[int(m.group(1))]
                r_c = float(m.group(2))
                if pid_c in cpts and did_c in dirs and p0_raw is not None and p1_raw is not None:
                    ax_c = dir_to_uvw(dirs[did_c])
                    ctr = to_uvw(cpts[pid_c])
                    a, b = to_uvw(p0_raw), to_uvw(p1_raw)
                    if float(np.linalg.norm(b - a)) > 0.03:
                        # 원호 근사 (8분할)
                        va = a - ctr
                        vb = b - ctr
                        e1 = va / max(1e-9, np.linalg.norm(va))
                        e2 = np.cross(ax_c, e1)
                        n2 = np.linalg.norm(e2)
                        if n2 > 1e-6:
                            e2 /= n2
                            ang = math.atan2(float(np.dot(vb, e2)), float(np.dot(vb, e1)))
                            if ang < 0:
                                ang += 2 * math.pi
                            segs = max(4, min(16, int(round(ang / (math.pi / 8)))))
                            out = []
                            prev = a
                            for k in range(1, segs + 1):
                                th = ang * k / segs
                                cur = ctr + r_c * (math.cos(th) * e1 + math.sin(th) * e2)
                                out.append((prev, cur))
                                prev = cur
                            return out
                    return []
        # fallback: 직선 연결
        if p0_raw is not None and p1_raw is not None:
            a, b = to_uvw(p0_raw), to_uvw(p1_raw)
            if float(np.linalg.norm(b - a)) > 0.05:
                return [(a, b)]
        return []

    def _is_outer_box_edge(fn: str, a: np.ndarray, b: np.ndarray) -> bool:
        tol = 0.08
        if fn in ("TOP", "BOTTOM"):
            if abs(a[0] - b[0]) < tol and (abs(a[0]) < tol or abs(a[0] - W) < tol): return True
            if abs(a[2] - b[2]) < tol and (abs(a[2]) < tol or abs(a[2] - D) < tol): return True
        elif fn in ("LEFT", "RIGHT"):
            if abs(a[1] - b[1]) < tol and (abs(a[1]) < tol or abs(a[1] - H) < tol): return True
            if abs(a[2] - b[2]) < tol and (abs(a[2]) < tol or abs(a[2] - D) < tol): return True
        elif fn in ("FRONT", "BACK"):
            if abs(a[0] - b[0]) < tol and (abs(a[0]) < tol or abs(a[0] - W) < tol): return True
            if abs(a[1] - b[1]) < tol and (abs(a[1]) < tol or abs(a[1] - H) < tol): return True
        return False

    def _parse_bool_tail(val: str) -> bool:
        m = re.search(r",\s*\.(T|F)\.\s*\)\s*$", val)
        return (m.group(1) == "T") if m else True

    def _sample_bspline_uvw(cval: str, p0_raw: Optional[np.ndarray], p1_raw: Optional[np.ndarray], n_samp: int = 20) -> List[np.ndarray]:
        """STEP B_SPLINE_CURVE_WITH_KNOTS Cox-de Boor 샘플러 (예외 시 양끝점 폴백)."""
        try:
            # 예: B_SPLINE_CURVE_WITH_KNOTS('', 3, (#1,#2,#3,#4), .UNSPECIFIED., .F., .F., (4,4), (0.,1.), .UNSPECIFIED.)
            idx_l = cval.find("(")
            if idx_l < 0:
                raise ValueError("no paren")
            inner = cval[idx_l + 1 : cval.rfind(")")]
            # 최상위 콤마 분리 (괄호 내부 무시)
            parts: List[str] = []
            depth = 0
            cur = []
            for ch in inner:
                if ch == "(":
                    depth += 1
                    cur.append(ch)
                elif ch == ")":
                    depth -= 1
                    cur.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(cur).strip())
                    cur = []
                else:
                    cur.append(ch)
            parts.append("".join(cur).strip())
            if len(parts) < 8:
                raise ValueError("short bspline")
            deg = int(parts[1])
            cp_ids = _refs(parts[2])
            if len(cp_ids) < 2 or any(cid_p not in cpts for cid_p in cp_ids):
                raise ValueError("missing cps")
            ctrl = np.vstack([to_uvw(cpts[cid_p]) for cid_p in cp_ids])
            n_ctrl = len(ctrl)
            mults = [int(x) for x in re.findall(r"[-+]?\d+", parts[6])]
            knot_vals = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[EDe][-+]?\d+)?", parts[7])]
            if not mults or len(mults) != len(knot_vals):
                raise ValueError("knot mismatch")
            knots: List[float] = []
            for kv, mv in zip(knot_vals, mults):
                knots.extend([kv] * max(1, mv))
            if len(knots) != n_ctrl + deg + 1:
                raise ValueError(f"knot len {len(knots)} != {n_ctrl + deg + 1}")
            # 열린 균일/비균일 매듭 구간에서 Cox-de Boor 평가
            u_lo = knots[deg]
            u_hi = knots[n_ctrl]
            if u_hi <= u_lo + 1e-12:
                raise ValueError("degenerate knots")
            # 직선 근사 길이에 비례하여 샘플 수 조절 (최소 8, 최대 24)
            chord_len = float(np.sum(np.linalg.norm(np.diff(ctrl, axis=0), axis=1)))
            if chord_len < 0.03:
                return []
            steps = max(8, min(n_samp, int(round(chord_len / 0.8)) + 4))
            pts_out: List[np.ndarray] = []
            for s in range(steps + 1):
                u = u_lo + (u_hi - u_lo) * (s / steps)
                if s == steps:
                    pts_out.append(ctrl[-1].copy())
                    continue
                if s == 0:
                    pts_out.append(ctrl[0].copy())
                    continue
                # span 찾기
                span = deg
                for j in range(deg, n_ctrl):
                    if knots[j] <= u < knots[j + 1]:
                        span = j
                        break
                # de Boor 점화식
                d_pts = [ctrl[span - deg + j].copy() for j in range(deg + 1)]
                for r_lvl in range(1, deg + 1):
                    for j in range(deg, r_lvl - 1, -1):
                        i_k = span - deg + j
                        denom = knots[i_k + deg + 1 - r_lvl] - knots[i_k]
                        alpha = (u - knots[i_k]) / denom if abs(denom) > 1e-12 else 0.0
                        d_pts[j] = (1.0 - alpha) * d_pts[j - 1] + alpha * d_pts[j]
                pts_out.append(d_pts[deg])
            return pts_out
        except Exception:
            if p0_raw is not None and p1_raw is not None:
                a, b = to_uvw(p0_raw), to_uvw(p1_raw)
                if float(np.linalg.norm(b - a)) > 0.03:
                    return [a, b]
            return []

    def _build_brep_edge(ec_id: int) -> Optional[BRepEdge]:
        if ec_id in brep_edge_cache:
            return brep_edge_cache[ec_id]
        ec_val = ents.get(ec_id, "")
        er = _refs(ec_val)
        if len(er) < 3:
            brep_edge_cache[ec_id] = None
            return None
        v0, v1, cid = er[0], er[1], er[2]
        p0_raw = cpts.get(vpts.get(v0, -1))
        p1_raw = cpts.get(vpts.get(v1, -1))
        if p0_raw is None or p1_raw is None:
            brep_edge_cache[ec_id] = None
            return None
        p0_u, p1_u = to_uvw(p0_raw), to_uvw(p1_raw)
        ec_ss = _parse_bool_tail(ec_val)
        cval = ents.get(cid, "")
        edge_obj: Optional[BRepEdge] = None
        if re.match(r"^LINE\s*\(", cval):
            if float(np.linalg.norm(p1_u - p0_u)) > 0.01:
                edge_obj = BRepEdge(ec_id=ec_id, kind="LINE", p0=p0_u, p1=p1_u, same_sense=ec_ss)
        elif re.match(r"^CIRCLE\s*\(", cval):
            m_c = re.search(r"#(\d+)\s*,\s*([-0-9.E+e]+)\s*\)", cval)
            if m_c and int(m_c.group(1)) in a2p:
                pid_c, did_c = a2p[int(m_c.group(1))]
                r_c = float(m_c.group(2))
                if pid_c in cpts and did_c in dirs and r_c >= 0.02:
                    edge_obj = BRepEdge(
                        ec_id=ec_id, kind="CIRCLE", p0=p0_u, p1=p1_u,
                        center=to_uvw(cpts[pid_c]), axis=dir_to_uvw(dirs[did_c]),
                        r=r_c, same_sense=ec_ss,
                    )
        elif re.match(r"^B_SPLINE_CURVE_WITH_KNOTS\s*\(", cval):
            poly = _sample_bspline_uvw(cval, p0_raw, p1_raw, n_samp=20)
            if len(poly) >= 2:
                edge_obj = BRepEdge(ec_id=ec_id, kind="BSPLINE", p0=poly[0], p1=poly[-1], same_sense=ec_ss, poly_pts=poly)
        else:
            if float(np.linalg.norm(p1_u - p0_u)) > 0.03:
                edge_obj = BRepEdge(ec_id=ec_id, kind="LINE", p0=p0_u, p1=p1_u, same_sense=ec_ss)
        brep_edge_cache[ec_id] = edge_obj
        return edge_obj

    brep_edge_cache: Dict[int, Optional[BRepEdge]] = {}
    brep_faces: List[BRepFace] = []

    face_plane_checks = [
        ("TOP",    1, 0.0), ("BOTTOM", 1, H),
        ("LEFT",   0, 0.0), ("RIGHT",  0, W),
        ("FRONT",  2, 0.0), ("BACK",   2, D),
    ]

    def _depth_from_face_local(val_uv: np.ndarray, fn: str) -> float:
        if fn == "FRONT":  return float(val_uv[2])
        if fn == "BACK":   return D - float(val_uv[2])
        if fn == "TOP":    return float(val_uv[1])
        if fn == "BOTTOM": return H - float(val_uv[1])
        if fn == "LEFT":   return float(val_uv[0])
        if fn == "RIGHT":  return W - float(val_uv[0])
        return 999.0

    for fid in best_faces:
        fval = ents.get(fid, "")
        r_f = _refs(fval)
        if not r_f:
            continue
        surf_id = r_f[-1]
        sval = ents.get(surf_id, "")
        st_name = sval.split("(")[0].strip()
        f_ss = _parse_bool_tail(fval)

        # 루프별 BRepEdge 수집 (FACE_OUTER_BOUND 여부 보존)
        f_loops: List[BRepLoop] = []
        pts: List[np.ndarray] = []
        ec_list: List[Tuple[int, int, int]] = []
        for bid in r_f[:-1]:
            bval = ents.get(bid, "")
            is_outer = bval.startswith("FACE_OUTER_BOUND")
            lid = bounds.get(bid)
            if not lid:
                continue
            l_edges: List[BRepEdge] = []
            for oe in loops.get(lid, []):
                ec = oedges.get(oe)
                if ec in edges:
                    er = _refs(ents[ec])
                    if len(er) >= 3:
                        v0, v1, cid = er[0], er[1], er[2]
                        ec_list.append((v0, v1, cid))
                        for vp in (v0, v1):
                            pid_v = vpts.get(vp)
                            if pid_v in cpts:
                                pts.append(cpts[pid_v])
                    be = _build_brep_edge(ec)
                    if be is not None:
                        l_edges.append(be)
            if l_edges:
                f_loops.append(BRepLoop(is_outer=is_outer, edges=l_edges))

        if not pts:
            continue

        # BRepFace 등록 + PLANE 외향 법선 계산
        uvws_all = np.vstack([to_uvw(p) for p in pts])
        bb_min = uvws_all.min(axis=0)
        bb_max = uvws_all.max(axis=0)
        span_all = bb_max - bb_min
        f_normal: Optional[np.ndarray] = None
        if st_name == "PLANE":
            sr_p = _refs(sval)
            if sr_p and sr_p[0] in a2p:
                _, did_p = a2p[sr_p[0]]
                if did_p in dirs:
                    f_normal = dir_to_uvw(dirs[did_p]) * (1.0 if f_ss else -1.0)

        has_big_circle = any(
            e.kind == "CIRCLE" and e.r >= 0.8 for lp in f_loops for e in lp.edges
        )
        bf = BRepFace(
            fid=fid, surf_type=st_name, normal=f_normal, loops=f_loops,
            bbox_min=bb_min, bbox_max=bb_max,
        )

        # 각인 측벽 탐지 (모든 면 유형: 외면에서 깊이 0~0.65mm 내, 폭 < 18mm, 큰 원 없음)
        if (not has_big_circle) and float(span_all.max()) < 18.0:
            for fn, ax_i, val_f in face_plane_checks:
                d_lo = abs(float(bb_min[ax_i]) - val_f)
                d_hi = abs(float(bb_max[ax_i]) - val_f)
                if max(d_lo, d_hi) <= 0.68 and float(span_all[ax_i]) <= 0.68:
                    # 외곽 평면과 평행하지 않은 측벽이거나 각인 깊이 안쪽
                    if st_name != "PLANE" or (f_normal is not None and abs(float(np.dot(f_normal, VIEW_OUT_NORMAL[fn]))) < 0.5):
                        bf.is_engraving_sidewall = True
                        bf.eng_face = fn
                        break

        brep_faces.append(bf)

        if re.match(r"^CYLINDRICAL_SURFACE\s*\(", sval):
            m = re.search(r"#(\d+)\s*,\s*([-0-9.E+e]+)\s*\)", sval)
            if not m:
                continue
            aid, r = int(m.group(1)), float(m.group(2))
            if r < 1.0 or aid not in a2p:
                continue
            pid, did = a2p[aid]
            if pid not in cpts or did not in dirs:
                continue
            ax = dir_to_uvw(dirs[did])
            org = to_uvw(cpts[pid])
            uvws = np.vstack([to_uvw(p) for p in pts])
            proj = (uvws - org[None, :]) @ ax
            t0, t1 = float(proj.min()), float(proj.max())
            if (t1 - t0) < 0.10:
                continue
            for k in range(3):
                if abs(ax[k]) > 1e-4:
                    if ax[k] < 0:
                        ax = -ax
                        t0, t1 = -t1, -t0
                    break
            p0 = org + t0 * ax
            p1 = org + t1 * ax
            raw_cyls.append(CylSeg(p0=p0, p1=p1, axis=ax, r=r))
        elif re.match(r"^CONICAL_SURFACE\s*\(", sval):
            r_refs = _refs(sval)
            m_nums = re.findall(r",\s*([-0-9.E+e]+)", sval)
            if not r_refs or len(m_nums) < 2:
                continue
            aid = r_refs[0]
            if aid not in a2p:
                continue
            pid, did = a2p[aid]
            if pid not in cpts or did not in dirs:
                continue
            ax = dir_to_uvw(dirs[did])
            org = to_uvw(cpts[pid])
            uvws = np.vstack([to_uvw(p) for p in pts])
            proj = (uvws - org[None, :]) @ ax
            diff = uvws - org[None, :]
            rad = np.linalg.norm(diff - proj[:, None] * ax[None, :], axis=1)
            if rad.max() < 0.8:
                continue
            # Creo STEP은 반각을 도(degree), 일부 CAD는 라디안으로 출력
            try:
                semi_raw = abs(float(m_nums[-1]))
                semi_deg = semi_raw if semi_raw > 1.57 else math.degrees(semi_raw)
            except Exception:
                semi_deg = 59.0
            if 5.0 <= semi_deg <= 85.0:
                t_lo, t_hi = float(proj.min()), float(proj.max())
                r_lo = float(rad[int(np.argmin(proj))])
                r_hi = float(rad[int(np.argmax(proj))])
                if abs(t_hi - t_lo) > 0.04 or abs(r_hi - r_lo) > 0.08:
                    ax_n = ax.copy()
                    for k in range(3):
                        if abs(ax_n[k]) > 1e-4:
                            if ax_n[k] < 0:
                                ax_n = -ax_n
                                t_lo, t_hi = -t_hi, -t_lo
                                r_lo, r_hi = r_hi, r_lo
                            break
                    p0_c = org + t_lo * ax_n
                    p1_c = org + t_hi * ax_n
                    cone_segs_raw.append(ConeSeg(p0=p0_c, p1=p1_c, r0=r_lo, r1=r_hi, axis=ax_n, semi_deg=semi_deg))
                # 118° 드릴 날끝(반각 ~59°) 판정용 등록
                if 45.0 <= semi_deg <= 70.0:
                    idx_min_r = int(np.argmin(rad))
                    idx_max_r = int(np.argmax(rad))
                    t_tip = float(proj[idx_min_r])
                    t_base = float(proj[idx_max_r])
                    if rad[idx_min_r] < 0.8:
                        tip_pt = org + t_tip * ax
                    else:
                        r_b = float(rad[idx_max_r])
                        sign = -1.0 if t_tip < t_base else 1.0
                        cone_h = r_b / math.tan(math.radians(semi_deg))
                        tip_pt = org + (t_base + sign * cone_h) * ax
                    base_ctr = org + t_base * ax
                    raw_cones.append((tip_pt, base_ctr, ax, float(rad[idx_max_r])))
        elif re.match(r"^TOROIDAL_SURFACE\s*\(", sval):
            r_refs = _refs(sval)
            m_nums = re.findall(r",\s*([-0-9.E+e]+)", sval)
            if r_refs and len(m_nums) >= 2 and r_refs[0] in a2p:
                pid, did = a2p[r_refs[0]]
                if pid in cpts and did in dirs:
                    maj_r = float(m_nums[-2])
                    min_r = float(m_nums[-1])
                    if maj_r >= 1.0 and min_r >= 0.25:
                        ax = dir_to_uvw(dirs[did])
                        org = to_uvw(cpts[pid])
                        uvws = np.vstack([to_uvw(p) for p in pts])
                        proj = (uvws - org[None, :]) @ ax
                        diff = uvws - org[None, :]
                        rad = np.linalg.norm(diff - proj[:, None] * ax[None, :], axis=1)
                        torus_segs.append(TorusSeg(
                            center=org, axis=ax,
                            r_min=float(max(0.0, rad.min())),
                            r_max=float(rad.max()),
                            t0=float(proj.min()), t1=float(proj.max()),
                        ))
        elif re.match(r"^PLANE\s*\(", sval):
            uvws = uvws_all
            span = span_all
            # 1) 각인 바닥 평면 탐지 (외면 법선 일치 + 깊이 0.08~0.65 mm + 큰 원형 엣지 제외 + 폭 < 35mm 문자)
            matched_eng = False
            if (not has_big_circle) and float(span.max()) < 35.0:
                for fn, ax_i, val_f in face_plane_checks:
                    if f_normal is not None and float(np.dot(f_normal, VIEW_OUT_NORMAL[fn])) <= 0.95:
                        continue
                    depth = abs(float(np.mean(uvws[:, ax_i])) - val_f)
                    if 0.08 <= depth <= 0.65 and float(np.max(np.abs(uvws[:, ax_i] - uvws[0, ax_i]))) < 0.04:
                        bf.is_engraving_bottom = True
                        bf.eng_face = fn
                        for v0, v1, cid in ec_list:
                            for a, b in _edge_polyline_uvw(v0, v1, cid):
                                engravings.append(EngravingStroke(face=fn, p0=a, p1=b))
                        matched_eng = True
                        break
            if matched_eng:
                continue
            # 2) 외곽 평면 위 추가 가공 엣지 (group_features 동축 개방면 판별용)
            for fn, ax_i, val_f in face_plane_checks:
                if float(np.max(np.abs(uvws[:, ax_i] - val_f))) < 0.05:
                    for v0, v1, cid in ec_list:
                        cval = ents.get(cid, "")
                        if re.match(r"^CIRCLE\s*\(", cval):
                            m = re.search(r"#(\d+)\s*,\s*([-0-9.E+e]+)\s*\)", cval)
                            if m and int(m.group(1)) in a2p:
                                pid_c, _ = a2p[int(m.group(1))]
                                r_c = float(m.group(2))
                                if pid_c in cpts and r_c >= 0.8:
                                    ctr = to_uvw(cpts[pid_c])
                                    key = (fn, round(float(ctr[0]), 1), round(float(ctr[1]), 1), round(float(ctr[2]), 1), round(r_c, 1))
                                    if key not in outer_circle_seen:
                                        outer_circle_seen.add(key)
                                        face_extra_edges.append(FaceExtraEdge(face=fn, kind="CIRCLE", center=ctr, r=r_c))
                        elif not re.match(r"^LINE\s*\(", cval):
                            for a, b in _edge_polyline_uvw(v0, v1, cid):
                                if not _is_outer_box_edge(fn, a, b):
                                    face_extra_edges.append(FaceExtraEdge(face=fn, kind="LINE", p0=a, p1=b))
                    break

    # 각인 문자 내부 섬(Island: O, P, A, B, D, R, 0, 8 등 외면 depth < 0.05의 소형 평면) 후처리 분류
    eng_face_2d_boxes: Dict[str, List[Tuple[float, float, float, float]]] = defaultdict(list)
    for bf in brep_faces:
        if bf.is_engraving_bottom and bf.eng_face:
            c0 = project_to_view(bf.eng_face, bf.bbox_min, (W, H, D))
            c1 = project_to_view(bf.eng_face, bf.bbox_max, (W, H, D))
            eng_face_2d_boxes[bf.eng_face].append((
                min(c0[0], c1[0]), min(c0[1], c1[1]),
                max(c0[0], c1[0]), max(c0[1], c1[1]),
            ))
    for bf in brep_faces:
        if bf.surf_type != "PLANE" or bf.is_engraving_bottom or bf.is_engraving_sidewall or bf.normal is None:
            continue
        span_bf = bf.bbox_max - bf.bbox_min
        if float(span_bf.max()) >= 12.0:
            continue
        if any(e.kind == "CIRCLE" and e.r >= 0.8 for lp in bf.loops for e in lp.edges):
            continue
        for fn, ax_i, val_f in face_plane_checks:
            if float(np.dot(bf.normal, VIEW_OUT_NORMAL[fn])) <= 0.95:
                continue
            d_mid = abs(0.5 * float(bf.bbox_min[ax_i] + bf.bbox_max[ax_i]) - val_f)
            if d_mid >= 0.05:
                continue
            corners = [
                project_to_view(fn, np.array([bf.bbox_min[0], bf.bbox_min[1], bf.bbox_min[2]]), (W, H, D)),
                project_to_view(fn, np.array([bf.bbox_max[0], bf.bbox_max[1], bf.bbox_max[2]]), (W, H, D)),
            ]
            bx0, bx1 = min(corners[0][0], corners[1][0]), max(corners[0][0], corners[1][0])
            by0, by1 = min(corners[0][1], corners[1][1]), max(corners[0][1], corners[1][1])
            hit_eng = False
            for ex0, ey0, ex1, ey1 in eng_face_2d_boxes.get(fn, []):
                if bx0 >= ex0 - 0.5 and bx1 <= ex1 + 0.5 and by0 >= ey0 - 0.5 and by1 <= ey1 + 0.5:
                    hit_eng = True
                    break
            if hit_eng:
                bf.is_engraving_bottom = True
                bf.eng_face = fn
                break

    # 동일 (축, 중심선, 반경) 분할 반원통 병합
    merged: List[CylSeg] = []

    def line_dist(p: np.ndarray, q: np.ndarray, d: np.ndarray) -> float:
        w = p - q
        return float(np.linalg.norm(w - np.dot(w, d) * d))

    for c in sorted(raw_cyls, key=lambda x: -x.r):
        hit = None
        for m in merged:
            if abs(m.r - c.r) < 0.08 and abs(float(np.dot(m.axis, c.axis))) > 0.999:
                if line_dist(c.p0, m.p0, m.axis) < 0.15:
                    # 1D 축상 구간이 겹치거나 인접할 때만 병합 (B_TOP ↔ B_BOT 격벽 보존!)
                    m_t0, m_t1 = 0.0, float(np.dot(m.p1 - m.p0, m.axis))
                    c_t0 = float(np.dot(c.p0 - m.p0, m.axis))
                    c_t1 = float(np.dot(c.p1 - m.p0, m.axis))
                    lo_m, hi_m = min(m_t0, m_t1), max(m_t0, m_t1)
                    lo_c, hi_c = min(c_t0, c_t1), max(c_t0, c_t1)
                    if lo_c <= hi_m + 0.35 and hi_c >= lo_m - 0.35:
                        hit = m
                        break
        if hit is None:
            merged.append(c)
        else:
            ts = [
                0.0,
                float(np.dot(hit.p1 - hit.p0, hit.axis)),
                float(np.dot(c.p0 - hit.p0, hit.axis)),
                float(np.dot(c.p1 - hit.p0, hit.axis)),
            ]
            t_min, t_max = min(ts), max(ts)
            base = hit.p0.copy()
            hit.p0 = base + t_min * hit.axis
            hit.p1 = base + t_max * hit.axis

    # 원뿔(118° 날끝)을 대응 실린더에 부착
    for tip_pt, base_ctr, ax, r_max in raw_cones:
        best_c = None
        best_d = 999.0
        for c in merged:
            if abs(float(np.dot(c.axis, ax))) > 0.995 and abs(c.r - r_max) < 0.6:
                d_ln = line_dist(base_ctr, c.p0, c.axis)
                d_end = min(float(np.linalg.norm(base_ctr - c.p0)), float(np.linalg.norm(base_ctr - c.p1)))
                if d_ln < 0.25 and d_end < 1.0 and d_end < best_d:
                    best_d = d_end
                    best_c = c
        if best_c is not None:
            # 중복 날끝 방지
            if all(float(np.linalg.norm(tip_pt - k)) > 0.5 for k in best_c.cones):
                best_c.cones.append(tip_pt)

    # 분할 원뿔대 병합 (동일 축/중심선/각도/구간 중첩)
    merged_cones: List[ConeSeg] = []
    for cn in cone_segs_raw:
        hit_cn = None
        for m in merged_cones:
            if abs(m.semi_deg - cn.semi_deg) < 0.5 and abs(float(np.dot(m.axis, cn.axis))) > 0.999:
                if line_dist(cn.p0, m.p0, m.axis) < 0.15:
                    m_len = float(np.dot(m.p1 - m.p0, m.axis))
                    c_t0 = float(np.dot(cn.p0 - m.p0, m.axis))
                    c_t1 = float(np.dot(cn.p1 - m.p0, m.axis))
                    if min(c_t0, c_t1) <= max(0.0, m_len) + 0.15 and max(c_t0, c_t1) >= min(0.0, m_len) - 0.15:
                        hit_cn = m
                        break
        if hit_cn is None:
            merged_cones.append(cn)
        else:
            cand = [(0.0, hit_cn.r0), (float(np.dot(hit_cn.p1 - hit_cn.p0, hit_cn.axis)), hit_cn.r1),
                    (float(np.dot(cn.p0 - hit_cn.p0, hit_cn.axis)), cn.r0),
                    (float(np.dot(cn.p1 - hit_cn.p0, hit_cn.axis)), cn.r1)]
            cand.sort(key=lambda x: x[0])
            base_cn = hit_cn.p0.copy()
            hit_cn.p0 = base_cn + cand[0][0] * hit_cn.axis
            hit_cn.r0 = cand[0][1]
            hit_cn.p1 = base_cn + cand[-1][0] * hit_cn.axis
            hit_cn.r1 = cand[-1][1]

    # 각인 선분 중복 제거 (동일 면, 동일 양끝점)
    uniq_eng: List[EngravingStroke] = []
    eng_seen = set()
    for eg in engravings:
        ka = (round(float(eg.p0[0]), 2), round(float(eg.p0[1]), 2), round(float(eg.p0[2]), 2))
        kb = (round(float(eg.p1[0]), 2), round(float(eg.p1[1]), 2), round(float(eg.p1[2]), 2))
        key = (eg.face, min(ka, kb), max(ka, kb))
        if key not in eng_seen:
            eng_seen.add(key)
            uniq_eng.append(eg)

    meta = {
        "n_solids": len(solid_ids),
        "selected_solid": best_solid,
        "bbox_raw_min": mn.round(3).tolist(),
        "bbox_raw_max": mx.round(3).tolist(),
        "n_raw_cyls": len(raw_cyls),
        "n_merged_cyls": len(merged),
        "n_cones": len(raw_cones),
        "cone_segs": merged_cones,
        "torus_segs": torus_segs,
        "face_extra_edges": face_extra_edges,
        "engravings": uniq_eng,
        "brep_faces": brep_faces,
    }
    return (W, H, D), merged, meta


# =============================================================================
# 2. 동축 피처 그룹핑 & 표준 유압 규격 자동 판별
# =============================================================================
def _touch_faces(p: np.ndarray, W: float, H: float, D: float, tol: float = 0.25) -> List[str]:
    fs = []
    if abs(p[1] - 0.0) < tol: fs.append("TOP")
    if abs(p[1] - H) < tol:   fs.append("BOTTOM")
    if abs(p[0] - 0.0) < tol: fs.append("LEFT")
    if abs(p[0] - W) < tol:   fs.append("RIGHT")
    if abs(p[2] - 0.0) < tol: fs.append("FRONT")
    if abs(p[2] - D) < tol:   fs.append("BACK")
    return fs


def _classify_group(g: FeatureGroup, dims: Tuple[float, float, float]) -> Tuple[str, str]:
    W, H, D = dims
    dias = sorted([round(s.dia, 2) for s in g.segs], reverse=True)
    max_len = max(s.length for s in g.segs)
    if g.entry_face == "INTERNAL" or any(s.is_oblique for s in g.segs):
        s0 = g.segs[0]
        # 수직(Y) 대비 각도 & 수평 대비 각도
        ang_v = math.degrees(math.acos(min(1.0, abs(float(s0.axis[1])))))
        return f"Ø{s0.dia:.1f}×{s0.length:.1f}L ({ang_v:.0f}°)", "경사드릴"

    def has_dia(lo: float, hi: float, max_l: Optional[float] = None) -> bool:
        return any(lo <= s.dia <= hi and (max_l is None or s.length <= max_l) for s in g.segs)

    # 카트리지 캐비티 & 표준 포트 판별
    if has_dia(29.5, 30.5, 4.5) and has_dia(20.0, 21.0):
        ext = [s for s in g.segs if 9.5 <= s.dia <= 10.6]
        note = f"NOSE Ø{ext[0].dia:.1f}" if ext else "카트리지"
        return "10W-2 CAVITY", note
    if has_dia(16.0, 17.0, 1.5) and has_dia(8.3, 9.2):
        drill = [s for s in g.segs if s.dia <= 8.6]
        extra = f" + Ø{drill[0].dia:.1f}×{drill[0].length:.0f}L" if drill else ""
        return f"PF 1/8 WASHER{extra}", "플러그/포트"
    if has_dia(22.0, 23.0, 2.0) and has_dia(11.3, 12.2):
        return "PF 1/4 WASHER", "포트/플러그"
    if has_dia(26.0, 27.0, 2.5) and has_dia(14.7, 15.6):
        return "PF 3/8 WASHER", "포트/플러그"
    if has_dia(29.0, 30.5, 2.5) and has_dia(18.5, 19.4):
        return "PF 1/2 WASHER", "포트/플러그"

    # 볼트 관통홀
    if g.thru and len(g.segs) == 1:
        d = g.segs[0].dia
        if 6.8 <= d <= 7.2:
            return "M6 BOLT (Ø7 THRU)", "취부볼트"
        if 8.8 <= d <= 9.2:
            return "M8 BOLT (Ø9 THRU)", "취부볼트"
        if 10.5 <= d <= 11.5:
            return f"Ø{d:.1f} THRU", "직통포트"

    # P12 O-Ring 포함 NG10 포트
    if g.thru and g.bottom_oring:
        core = [s for s in g.segs if s.dia < 14.0]
        cd = core[0].dia if core else dias[-1]
        return f"Ø{cd:.1f} THRU", "하면 P12(Ø16×1.7)"
    if has_dia(15.7, 16.3, 2.3) and has_dia(9.5, 12.0):
        core = [s for s in g.segs if s.dia < 14.0]
        cd = core[0].dia if core else dias[-1]
        return f"Ø{cd:.1f}×{max_len:.1f}L", "하면 P12(Ø16×1.7)"

    # 일반 단일/다단 홀
    main_d = min(dias) if len(dias) > 1 else dias[0]
    if g.thru:
        return f"Ø{main_d:.1f} THRU", "관통"
    if g.cones:
        return f"Ø{main_d:.1f}×{max_len:.1f}L (118°)", "블라인드"
    return f"Ø{main_d:.1f}×{max_len:.1f}L", ("다단홀" if len(g.segs) > 1 else "홀")


def group_features(
    cyls: List[CylSeg],
    dims: Tuple[float, float, float],
    cone_segs: Optional[List[ConeSeg]] = None,
    face_extra_edges: Optional[List[FaceExtraEdge]] = None,
) -> List[FeatureGroup]:
    W, H, D = dims
    cone_segs = cone_segs or []
    face_extra_edges = face_extra_edges or []
    clusters: List[List[CylSeg]] = []

    def line_dist(p: np.ndarray, q: np.ndarray, d: np.ndarray) -> float:
        w = p - q
        return float(np.linalg.norm(w - np.dot(w, d) * d))

    for c in cyls:
        placed = False
        if not c.is_oblique:
            for cl in clusters:
                ref = cl[0]
                if not ref.is_oblique and abs(float(np.dot(ref.axis, c.axis))) > 0.999:
                    if line_dist(c.p0, ref.p0, ref.axis) < 0.35:
                        cl.append(c)
                        placed = True
                        break
        if not placed:
            clusters.append([c])

    def _coaxial_touch_faces(p_ref: np.ndarray, ax: np.ndarray, t_lo: float, t_hi: float) -> set:
        """원통 끝점 + 인접 원뿔 끝점 + 동축 외면 CIRCLE을 모두 확인하여 외면 개방면(진입면) 판별."""
        touched = set()
        # 동축 원뿔 끝점 확인 (원뿔 챔퍼/테이퍼 진입 포트 포착!)
        for cn in cone_segs:
            if abs(float(np.dot(cn.axis, ax))) > 0.995 and line_dist(cn.p0, p_ref, ax) < 0.35:
                tc0 = float(np.dot(cn.p0 - p_ref, ax))
                tc1 = float(np.dot(cn.p1 - p_ref, ax))
                c_lo, c_hi = min(tc0, tc1), max(tc0, tc1)
                if c_lo <= t_hi + 9.0 and c_hi >= t_lo - 9.0:
                    touched.update(_touch_faces(cn.p0, W, H, D))
                    touched.update(_touch_faces(cn.p1, W, H, D))
        # 동축 외곽 평면 원형 개구부 확인
        for fe in face_extra_edges:
            if fe.kind == "CIRCLE" and fe.center is not None:
                if line_dist(fe.center, p_ref, ax) < 0.35:
                    tf = float(np.dot(fe.center - p_ref, ax))
                    # 해당 면이 축과 수직일 때만 인정
                    fn_ax = view_normal_axis(fe.face)
                    if abs(float(np.dot(fn_ax, ax))) > 0.99:
                        if t_lo - 16.0 <= tf <= t_hi + 16.0:
                            touched.add(fe.face)
        return touched

    # 클러스터 → FeatureGroup (단, 분리된 B_TOP / B_BOT 처럼 축상 간격이 큰 경우 분리!)
    raw_groups: List[FeatureGroup] = []
    for cl in clusters:
        ax = cl[0].axis
        if cl[0].is_oblique:
            all_cones = [cn for s in cl for cn in s.cones]
            ts_ob = [float(np.dot(pt - cl[0].p0, ax)) for s in cl for pt in (s.p0, s.p1)]
            mid = cl[0].p0 + 0.5 * (min(ts_ob) + max(ts_ob)) * ax
            raw_groups.append(FeatureGroup(
                fid="", entry_face="INTERNAL", axis=ax, anchor=mid,
                segs=list(cl), cones=all_cones, thru=False, open_faces=set()
            ))
            continue

        origin = cl[0].p0.copy()
        items = []
        for s in cl:
            t0 = float(np.dot(s.p0 - origin, ax))
            t1 = float(np.dot(s.p1 - origin, ax))
            items.append((min(t0, t1), max(t0, t1), s))
        items.sort(key=lambda x: x[0])

        sublists: List[List[CylSeg]] = []
        sub_ranges: List[List[float]] = []
        cur_end = -1e9
        for t0, t1, s in items:
            if not sublists or t0 > cur_end + 9.0:
                sublists.append([s])
                sub_ranges.append([t0, t1])
                cur_end = t1
            else:
                sublists[-1].append(s)
                sub_ranges[-1][1] = max(sub_ranges[-1][1], t1)
                cur_end = max(cur_end, t1)

        for sub, (rng_lo, rng_hi) in zip(sublists, sub_ranges):
            f_all = set()
            all_cones = []
            for s in sub:
                f_all.update(_touch_faces(s.p0, W, H, D))
                f_all.update(_touch_faces(s.p1, W, H, D))
                all_cones.extend(s.cones)
            # 원뿔/외면 원 기반 진입면 보강 (단, sub가 실제로 외면에 닿는 쪽만)
            extra_t = _coaxial_touch_faces(origin, ax, rng_lo, rng_hi)
            # 반대편에 별도의 sub가 존재하는 경우(B_TOP vs B_BOT), 자기 쪽 면만 취함!
            is_y = abs(ax[1]) > 0.99
            is_x = abs(ax[0]) > 0.99
            is_z = abs(ax[2]) > 0.99
            if len(sublists) > 1:
                span_mid = 0.5 * (rng_lo + rng_hi)
                all_lo = min(r[0] for r in sub_ranges)
                all_hi = max(r[1] for r in sub_ranges)
                # 실제로 가장자리에 가까운 쪽 외면만 유지
                filtered_extra = set()
                for fn in extra_t:
                    if fn == "TOP" and abs(rng_lo - all_lo) < 1.0: filtered_extra.add(fn)
                    elif fn == "BOTTOM" and abs(rng_hi - all_hi) < 1.0: filtered_extra.add(fn)
                    elif fn == "LEFT" and abs(rng_lo - all_lo) < 1.0: filtered_extra.add(fn)
                    elif fn == "RIGHT" and abs(rng_hi - all_hi) < 1.0: filtered_extra.add(fn)
                    elif fn == "FRONT" and abs(rng_lo - all_lo) < 1.0: filtered_extra.add(fn)
                    elif fn == "BACK" and abs(rng_hi - all_hi) < 1.0: filtered_extra.add(fn)
                extra_t = filtered_extra
            touched = f_all | extra_t

            thru = False
            open_f = set()
            bot_or = any(15.6 <= s.dia <= 16.4 and s.length <= 2.4 for s in sub) and ("BOTTOM" in touched)
            if is_y:
                open_f = touched & {"TOP", "BOTTOM"}
                thru = ("TOP" in open_f and "BOTTOM" in open_f)
                face = "TOP" if ("TOP" in open_f or thru) else ("BOTTOM" if "BOTTOM" in open_f else "INTERNAL")
            elif is_x:
                open_f = touched & {"LEFT", "RIGHT"}
                thru = ("LEFT" in open_f and "RIGHT" in open_f)
                face = "RIGHT" if "RIGHT" in open_f else ("LEFT" if "LEFT" in open_f else "INTERNAL")
            elif is_z:
                open_f = touched & {"FRONT", "BACK"}
                thru = ("FRONT" in open_f and "BACK" in open_f)
                face = "FRONT" if ("FRONT" in open_f or thru) else ("BACK" if "BACK" in open_f else "INTERNAL")
            else:
                face = "INTERNAL"

            # 양면 개방 관통홀: 전 축(X/Y/Z)에서 더 큰 외면 직경(카운터보어/오링포켓)을 가진 쪽을 주 진입면으로 설정
            if thru and len(open_f) == 2:
                fa, fb = ("LEFT", "RIGHT") if is_x else (("TOP", "BOTTOM") if is_y else ("FRONT", "BACK"))
                d_a = max((s.dia for s in sub if fa in _touch_faces(s.p0, W, H, D) or fa in _touch_faces(s.p1, W, H, D)), default=0.0)
                d_b = max((s.dia for s in sub if fb in _touch_faces(s.p0, W, H, D) or fb in _touch_faces(s.p1, W, H, D)), default=0.0)
                if d_a > d_b + 1.0:
                    face = fa
                elif d_b > d_a + 1.0:
                    face = fb

            p_ref = sub[0].p0
            anchor = p_ref.copy()
            if face == "TOP":      anchor[1] = 0.0
            elif face == "BOTTOM": anchor[1] = H
            elif face == "LEFT":   anchor[0] = 0.0
            elif face == "RIGHT":  anchor[0] = W
            elif face == "FRONT":  anchor[2] = 0.0
            elif face == "BACK":   anchor[2] = D

            raw_groups.append(FeatureGroup(
                fid="", entry_face=face, axis=ax, anchor=anchor,
                segs=sub, cones=all_cones, thru=thru, bottom_oring=bot_or, open_faces=open_f
            ))

    # 교차 유로로 끊긴 직교 INTERNAL 드릴 조각을 동일 축 상위 진입 그룹에 병합
    # (양쪽 외면에 각각 닿아 있는 B_TOP / B_BOT 은 entry_face != 'INTERNAL' 이므로 절대 합치지 않음!)
    merged_groups: List[FeatureGroup] = []
    entry_groups = [g for g in raw_groups if g.entry_face != "INTERNAL"]
    internal_groups = [g for g in raw_groups if g.entry_face == "INTERNAL"]
    for ig in internal_groups:
        absorbed = False
        if not ig.segs[0].is_oblique:
            ig_max_d = max(s.dia for s in ig.segs)
            for eg in entry_groups:
                if abs(float(np.dot(eg.axis, ig.axis))) > 0.999 and line_dist(ig.anchor, eg.anchor, eg.axis) < 0.35:
                    eg_min_d = min(s.dia for s in eg.segs)
                    if ig_max_d <= eg_min_d + 0.5:
                        eg.segs.extend(ig.segs)
                        eg.cones.extend(ig.cones)
                        absorbed = True
                        break
        else:
            # 교차 유로(M8 등)로 끊긴 동일 직선상 경사드릴(is_oblique=True) 병합
            ig_d = max(s.dia for s in ig.segs)
            for mg in merged_groups:
                if not mg.segs or not mg.segs[0].is_oblique:
                    continue
                mg_d = max(s.dia for s in mg.segs)
                if (
                    abs(float(np.dot(mg.axis, ig.axis))) > 0.995
                    and line_dist(ig.anchor, mg.anchor, mg.axis) < 0.35
                    and abs(mg_d - ig_d) <= 0.3
                ):
                    mg.segs.extend(ig.segs)
                    mg.cones.extend(ig.cones)
                    ts_m = [float(np.dot(pt - mg.anchor, mg.axis)) for s in mg.segs for pt in (s.p0, s.p1)]
                    mg.anchor = mg.anchor + 0.5 * (min(ts_m) + max(ts_m)) * mg.axis
                    absorbed = True
                    break
        if not absorbed:
            merged_groups.append(ig)

    all_groups = entry_groups + merged_groups

    # ID 부여: T1.., B1.., R1.., L1.., F1.., K1.., OB1..
    prefix_map = {"TOP": "T", "BOTTOM": "B", "RIGHT": "R", "LEFT": "L", "FRONT": "F", "BACK": "K", "INTERNAL": "OB"}
    face_order = {"TOP": 0, "BOTTOM": 1, "RIGHT": 2, "LEFT": 3, "FRONT": 4, "BACK": 5, "INTERNAL": 6}
    all_groups.sort(key=lambda g: (face_order.get(g.entry_face, 9), round(g.anchor[0], 1), round(g.anchor[1], 1), round(g.anchor[2], 1)))

    cnt = defaultdict(int)
    for g in all_groups:
        pf = prefix_map.get(g.entry_face, "H")
        cnt[pf] += 1
        g.fid = f"{pf}{cnt[pf]}"
        g.spec_label, g.note = _classify_group(g, dims)
    return all_groups


# =============================================================================
# 2-1. Creo PRT 가공홀 파일명 & font3d 각인 파서 + CAVITY 매칭 + 각인 OCR
# =============================================================================
STD_PORT_LABELS: Dict[str, str] = {
    "PF18": "PF1/8", "PF1_8": "PF1/8", "PF1-8": "PF1/8",
    "PF14": "PF1/4", "PF1_4": "PF1/4", "PF1-4": "PF1/4",
    "PF38": "PF3/8", "PF3_8": "PF3/8", "PF3-8": "PF3/8",
    "PF12": "PF1/2", "PF1_2": "PF1/2", "PF1-2": "PF1/2",
    "PF34": "PF3/4", "PF3_4": "PF3/4", "PF3-4": "PF3/4",
    "PF1":  "PF1",   "PF114": "PF1-1/4", "PF1-1_4": "PF1-1/4", "PF1-1_2": "PF1-1/2",
    "PT18": "PT1/8", "PT14": "PT1/4", "PT38": "PT3/8", "PT12": "PT1/2", "PT34": "PT3/4", "PT114": "PT1-1/4",
    "M7_PLUG": "M7 PLUG", "M7PLUG_TOOL": "M7 PLUG",
}

def _load_sun_winner_cavity_db() -> Tuple[Dict[str, Dict], Dict[str, str]]:
    """sun_winner_cavity_db.json에서 Sun/Winner 호환 A시리즈 캐비티 22종 DB 및 별칭 맵 로드."""
    db_path = Path(__file__).with_name("sun_winner_cavity_db.json")
    sun_db: Dict[str, Dict] = {}
    alias_map: Dict[str, str] = {}
    if not db_path.exists():
        return sun_db, alias_map
    try:
        payload = json.loads(db_path.read_text(encoding="utf-8"))
        for ent in payload.get("cavities", []):
            ck = str(ent["canonical_key"]).upper().strip()
            sun_db[ck] = ent
            for al in list(ent.get("aliases", [])) + [ent.get("sun_code", ""), ck]:
                au = str(al).upper().strip()
                if au:
                    alias_map[au] = ck
    except Exception as ex:
        print(f"[WARN] sun_winner_cavity_db.json 로드 실패: {ex}")
    return sun_db, alias_map


def _load_limsco_cavity_port_db() -> Dict:
    """limsco_cavity_port_db.json (2022~2026 5개년 발주도면 학습 DB) 로드."""
    db_path = Path(__file__).with_name("limsco_cavity_port_db.json")
    if not db_path.exists():
        return {}
    try:
        return json.loads(db_path.read_text(encoding="utf-8"))
    except Exception as ex:
        print(f"[WARN] limsco_cavity_port_db.json 로드 실패: {ex}")
        return {}


SUN_WINNER_DB, SUN_ALIAS_MAP = _load_sun_winner_cavity_db()
LIMSCO_DB = _load_limsco_cavity_port_db()
if LIMSCO_DB.get("std_port_labels"):
    STD_PORT_LABELS.update({str(k).upper(): str(v) for k, v in LIMSCO_DB["std_port_labels"].items()})

PT_TAPER_PORTS: List[Dict] = list(LIMSCO_DB.get("pt_taper_ports", [])) or [
    {"label": "PT1/8",   "d0_min": 7.6,  "d0_max": 9.4,  "semi_deg_range": [1.4, 8.0]},
    {"label": "PT1/4",   "d0_min": 10.2, "d0_max": 12.2, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT3/8",   "d0_min": 13.2, "d0_max": 15.4, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT1/2",   "d0_min": 17.0, "d0_max": 19.6, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT3/4",   "d0_min": 21.8, "d0_max": 24.8, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT1",     "d0_min": 27.5, "d0_max": 31.0, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT1-1/4", "d0_min": 36.2, "d0_max": 40.2, "semi_deg_range": [1.4, 8.0]},
    {"label": "PT1-1/2", "d0_min": 42.5, "d0_max": 47.0, "semi_deg_range": [1.4, 8.0]},
]
JIS_ORING_DB: List[Dict] = list(LIMSCO_DB.get("jis_orings", []))
LIMSCO_FORBID_BY_KEY: Dict[str, List[Tuple[float, float]]] = {}
LIMSCO_NO_LS_KEYS: set = set()

# 비-Sun 표준 포트/플러그/카트리지 캐비티 + Sun/Winner A시리즈 22종 통합 DB
CAVITY_DB: List[Tuple[str, str, List[Tuple[float, float]], bool]] = []
if LIMSCO_DB.get("pf_ports"):
    for _ent in LIMSCO_DB["pf_ports"]:
        CAVITY_DB.append((
            str(_ent["key"]).upper(),
            str(_ent["label"]),
            [(float(r[0]), float(r[1])) for r in _ent.get("sig_ranges", [])],
            False,
        ))
else:
    CAVITY_DB.extend([
        ("M7_PLUG", "M7 PLUG", [(12.4, 13.6), (6.5, 7.5), (5.5, 6.4)], False),
        ("PF18",    "PF1/8",   [(16.0, 18.6), (8.2, 10.1)], False),
        ("PF14",    "PF1/4",   [(21.8, 24.8), (11.1, 13.8)], False),
        ("PF38",    "PF3/8",   [(25.0, 28.8), (14.5, 17.8)], False),
        ("PF12",    "PF1/2",   [(29.0, 34.8), (18.2, 21.8)], False),
        ("PF34",    "PF3/4",   [(41.0, 46.5), (23.5, 27.2)], False),
        ("PF1",     "PF1",     [(47.5, 55.0), (29.5, 34.0)], False),
        ("PF1-1_4", "PF1-1/4", [(52.0, 56.0), (38.5, 42.5)], False),
        ("PF1-1_2", "PF1-1/2", [(59.5, 64.0), (44.0, 48.5)], False),
    ])

CAVITY_DB.extend([
    ("PT18",  "PT1/8",   [(8.0, 9.6)], False),
    ("PT14",  "PT1/4",   [(10.6, 13.6)], False),
    ("PT38",  "PT3/8",   [(13.8, 17.0)], False),
    ("PT12",  "PT1/2",   [(17.8, 21.5)], False),
    ("PT34",  "PT3/4",   [(22.0, 26.2)], False),
    ("PT1",   "PT1",     [(28.0, 33.2)], False),
    ("PT114", "PT1-1/4", [(37.0, 43.6)], False),
    ("PT112", "PT1-1/2", [(43.0, 49.5)], False),
])

if LIMSCO_DB.get("cavities"):
    for _ent in LIMSCO_DB["cavities"]:
        _ck = str(_ent["key"]).upper()
        CAVITY_DB.append((
            _ck,
            str(_ent["label"]),
            [(float(r[0]), float(r[1])) for r in _ent.get("sig_ranges", [])],
            True,
        ))
        if _ent.get("forbid_ranges"):
            LIMSCO_FORBID_BY_KEY[_ck] = [(float(r[0]), float(r[1])) for r in _ent["forbid_ranges"]]
        if not _ent.get("ls_required", True):
            LIMSCO_NO_LS_KEYS.add(_ck)

for _ck, _ent in SUN_WINNER_DB.items():
    CAVITY_DB.append((
        _ck,
        str(_ent.get("sun_code", _ck)),
        [(float(r[0]), float(r[1])) for r in _ent.get("sig_ranges", [])],
        True,
    ))


def _normalize_cav_key(name: str) -> str:
    s = name.upper().strip()
    s = re.sub(r"(\s*\(\d+\))+$", "", s).strip()
    s = re.sub(r"^CAV_", "", s)
    if s in SUN_ALIAS_MAP:
        return SUN_ALIAS_MAP[s]
    s_clean = re.sub(r"([_\-](LS|BOTTOMLESS|BOTTEMLESS|ALL|\d{2}[_\-]\d{2}))+$", "", s).strip()
    if s_clean in SUN_ALIAS_MAP:
        return SUN_ALIAS_MAP[s_clean]
    if s_clean.startswith("ISO_7789") or s_clean.startswith("ISO-7789"):
        return s_clean.replace("_", "-")
    if s_clean in ("PF114", "PF1-1/4", "PF1_1_4"):
        return "PF1-1_4"
    if s_clean in ("PF112", "PF1-1/2", "PF1_1_2"):
        return "PF1-1_2"
    if s_clean in ("PT114", "PT1-1/4", "PT1-1_4", "PT1_1_4"):
        return "PT114"
    if s_clean in ("PT112", "PT1-1/2", "PT1-1_2", "PT1_1_2"):
        return "PT112"
    if s_clean in ("10W2",):
        return "10W-2"
    if s_clean in ("CAV 3C", "CAV-3C", "3C"):
        return "CAV-3C"
    return s_clean


def _detect_1sh10_cavity(g: FeatureGroup, dims: Tuple[float, float, float]) -> Optional[Tuple[str, float]]:
    """1SH10 (A16927) 카트리지 셔틀 밸브 캐비티 자동 감지 + 실제 진입면 방향 교정.
    필수 동축 직경 4단: Ø11.25(1.5~6L) -> Ø10.0(4~12L) -> Ø8.6(3.5~10L) -> Ø6.0(2.5~9L).
    반환: (real_entry_face, sh10_start_depth_mm) 또는 None
    """
    if g.entry_face == "INTERNAL" or not g.segs:
        return None
    s11 = [s for s in g.segs if 11.15 <= s.dia <= 11.35 and 1.5 <= s.length <= 6.0]
    s10 = [s for s in g.segs if 9.80 <= s.dia <= 10.20 and 4.0 <= s.length <= 12.0]
    s86 = [s for s in g.segs if 8.40 <= s.dia <= 8.80 and 3.5 <= s.length <= 10.0]
    s60 = [s for s in g.segs if 5.80 <= s.dia <= 6.20 and 2.5 <= s.length <= 9.0]
    if not (s11 and s10 and s86 and s60):
        return None
    seg11 = s11[0]
    seg60 = s60[0]
    m11 = 0.5 * (seg11.p0 + seg11.p1)
    m60 = 0.5 * (seg60.p0 + seg60.p1)
    inward = m60 - m11
    nrm = float(np.linalg.norm(inward))
    if nrm < 1e-4:
        return None
    inward /= nrm
    in_normals = {
        "LEFT":   np.array([1.0,  0.0,  0.0]),
        "RIGHT":  np.array([-1.0, 0.0,  0.0]),
        "TOP":    np.array([0.0,  1.0,  0.0]),
        "BOTTOM": np.array([0.0, -1.0,  0.0]),
        "FRONT":  np.array([0.0,  0.0,  1.0]),
        "BACK":   np.array([0.0,  0.0, -1.0]),
    }
    real_face = max(in_normals.items(), key=lambda kv: float(np.dot(inward, kv[1])))[0]
    d0 = _depth_from_face_3d(seg11.p0, real_face, dims)
    d1 = _depth_from_face_3d(seg11.p1, real_face, dims)
    return (real_face, min(d0, d1))


def _detect_entry_std_port_on_face(
    g: FeatureGroup,
    fn: str,
    dims: Tuple[float, float, float],
    max_depth: float = 22.0,
) -> Optional[Tuple[str, str]]:
    """임의의 외곽면 fn 기준 깊이 <= max_depth 구간의 진입 시퀀스로 표준 PF / M7 PLUG 감지.
    반환: (norm_key, display_label) 또는 None
    """
    if fn == "INTERNAL" or not g.segs:
        return None
    segs_d = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, fn, dims)
        d1 = _depth_from_face_3d(s.p1, fn, dims)
        lo, hi = min(d0, d1), max(d0, d1)
        if lo <= max_depth:
            segs_d.append((lo, hi, s.dia))
    if not segs_d:
        return None
    segs_d.sort(key=lambda x: (x[0], -x[2]))
    if segs_d[0][0] > 0.25:
        return None
    if max_depth < 1e6:
        # 국부 진입 검사: 반대편 캐비티/포트가 동축 관통된 경우, 진입면부터 직경이 다시 커지기 직전까지만 추출
        entry_segs = [segs_d[0]]
        prev_dia = segs_d[0][2]
        for seg_it in segs_d[1:]:
            if seg_it[2] > prev_dia + 0.35:
                break
            entry_segs.append(seg_it)
            prev_dia = seg_it[2]
            if len(entry_segs) >= 4:
                break
        segs_d = entry_segs
    dias_u = set(round(x[2], 1) for x in segs_d)
    if len(dias_u) > 4:
        return None
    d_ent = segs_d[0][2]
    d_next = segs_d[1][2] if len(segs_d) >= 2 else 0.0
    all_d = [x[2] for x in segs_d]

    std_specs = [
        ("M7_PLUG", "M7 PLUG", (12.4, 13.6), (6.6, 7.4),   (5.6, 6.4)),
        ("PF18",    "PF1/8",   (16.8, 18.6), (9.3, 10.0),  (8.2, 9.0)),
        ("PF14",    "PF1/4",   (22.5, 24.8), (12.8, 13.6), (11.1, 12.0)),
        ("PF38",    "PF3/8",   (26.8, 28.8), (16.2, 17.2), (14.6, 15.5)),
        ("PF12",    "PF1/2",   (32.5, 35.0), (20.5, 21.6), (18.2, 19.2)),
        ("PF34",    "PF3/4",   (43.0, 46.5), (25.8, 27.0), (23.6, 24.8)),
        ("PF1",     "PF1",     (50.0, 55.0), (32.5, 34.0), (29.8, 31.2)),
        ("PF1-1_4", "PF1-1/4", (52.0, 56.0), (38.8, 42.5), (38.5, 40.5)),
        ("PF1-1_2", "PF1-1/2", (59.5, 64.0), (44.2, 48.5), (44.0, 46.2)),
    ]
    for key, lbl, r_ent, r_thd, r_tap in std_specs:
        if r_ent[0] <= d_ent <= r_ent[1] and r_thd[0] <= d_next <= r_thd[1]:
            if any(r_tap[0] <= dd <= r_tap[1] for dd in all_d) or len(segs_d) == 2:
                return (key, lbl)
    return None


def _detect_entry_pt_port_on_face(
    g: FeatureGroup,
    fn: str,
    dims: Tuple[float, float, float],
    cone_segs: List[ConeSeg],
) -> Optional[str]:
    """진입면 fn 동축 테이퍼 원뿔(semi_deg 1.4°~8.0°, 실측 Creo 5.0° 포함)로 PT1/8~PT1-1/2 감지."""
    if fn == "INTERNAL" or not cone_segs:
        return None
    for cn in cone_segs:
        if abs(float(np.dot(cn.axis, g.axis))) < 0.995:
            continue
        wv = cn.p0 - g.anchor
        if float(np.linalg.norm(wv - np.dot(wv, g.axis) * g.axis)) > 0.45:
            continue
        dc0 = _depth_from_face_3d(cn.p0, fn, dims)
        dc1 = _depth_from_face_3d(cn.p1, fn, dims)
        if min(dc0, dc1) > 0.25:
            continue
        d_nom = 2.0 * min(cn.r0, cn.r1)
        for pt in PT_TAPER_PORTS:
            lo_a, hi_a = pt.get("semi_deg_range", [1.4, 8.0])
            if lo_a <= cn.semi_deg <= hi_a and pt["d0_min"] <= d_nom <= pt["d0_max"]:
                return str(pt["label"])
    return None


def _detect_entry_std_port(g: FeatureGroup, dims: Tuple[float, float, float]) -> Optional[Tuple[str, str]]:
    """진입면 순서 + 고유 직경 수(<=4) 기반으로 표준 PF / M7 PLUG 1차 확정.
    반환: (norm_key, display_label) 또는 None
    """
    if g.entry_face == "INTERNAL" or g.is_1sh10 or not g.segs:
        return None
    dias_u = set(round(s.dia, 1) for s in g.segs)
    if len(dias_u) > 4:
        return None
    return _detect_entry_std_port_on_face(g, g.entry_face, dims, max_depth=1e9)


def _format_std_port_or_cavity(prt_name: str) -> Tuple[str, bool]:
    """(표시명, is_cavity) 반환. 표준 포트는 PF1/2 등 표기, 캐비티는 3D 가공홀 파일명 그대로!"""
    up = prt_name.upper().strip()
    if up in STD_PORT_LABELS:
        return STD_PORT_LABELS[up], False
    if up.startswith("PF") or up.startswith("PT") or "PLUG" in up:
        return prt_name.strip(), False
    return prt_name.strip(), True


def find_companion_prt(inp_path: Path) -> Optional[Path]:
    """입력 STEP/PRT와 대응되는 최고 버전 .prt 파일 자동 탐색."""
    if re.search(r"\.prt(\.\d+)?$", inp_path.name, flags=re.I):
        return inp_path
    base = re.sub(r"(_asm|_assy)?\.(stp|step)$", "", inp_path.name, flags=re.I)
    folder = inp_path.parent
    cands: List[Tuple[int, Path]] = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        m = re.match(r"^(.+?)\.prt(?:\.(\d+))?$", p.name, flags=re.I)
        if not m:
            continue
        p_base = m.group(1)
        if p_base.lower() == base.lower():
            ver = int(m.group(2)) if m.group(2) else 0
            cands.append((ver, p))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    return cands[-1][1]


def _read_creo_varint(buf: bytes, pos: int) -> Tuple[int, bytes, int]:
    b0 = buf[pos]
    if b0 < 0x80:
        return b0, buf[pos : pos + 1], pos + 1
    if b0 < 0xC0:
        return ((b0 & 0x3F) << 8) | buf[pos + 1], buf[pos : pos + 2], pos + 2
    if b0 < 0xE0:
        return ((b0 & 0x1F) << 16) | (buf[pos + 1] << 8) | buf[pos + 2], buf[pos : pos + 3], pos + 3
    return int.from_bytes(buf[pos + 1 : pos + 5], "big"), buf[pos : pos + 5], pos + 5


def _decode_creo_double(buf: bytes, pos: int) -> Tuple[Optional[float], int]:
    """Creo 7.0 바이너리 압축 IEEE-754 big-endian double 디코더."""
    if pos >= len(buf):
        return None, pos
    tag = buf[pos]
    pos += 1
    if tag == 0x18:
        return 0.0, pos
    tbl = {
        0x46: (b"\x40", 7), 0x47: (b"\x40", 1), 0x48: (b"\x40", 2),
        0x49: (b"\x40", 3), 0x4A: (b"\x40", 6), 0x4B: (b"\x40", 4), 0x4C: (b"\x40", 5),
        0x2D: (b"\xC0", 7), 0x2E: (b"\xC0", 1), 0x2F: (b"\xC0", 2),
        0x30: (b"\xC0", 3), 0x31: (b"\xC0", 6), 0x32: (b"\xC0", 4), 0x33: (b"\xC0", 5),
        0x45: (b"\x3F", 7), 0x2C: (b"\xBF", 7),
        0x8E: (b"\xC0\x03", 6),
    }
    if tag in tbl:
        prefix, n = tbl[tag]
        if pos + n > len(buf):
            return None, pos
        raw = prefix + buf[pos : pos + n]
        raw = raw + bytes(max(0, 8 - len(raw)))
        return struct.unpack(">d", raw[:8])[0], pos + n
    return None, pos


_CREO_AUTO_NAME_RE = re.compile(
    r"^(EXTRUDE|REVOLVE|ROUND|CHAMFER|HOLE|DTM|A_|CSYS|COPY|MIRROR|PATTERN|GROUP|"
    r"COSMETIC|SKETCH|CURVE|SURFACE|BLEND|SWEEP|RIB|SHELL|DRAFT|OFFSET|FILL|"
    r"MERGE|TRIM|EXTEND|DATUM|AXIS|PLANE|POINT|FEAT|PROTRUSION|CUT|SLOT|BOSS|"
    r"RIGHT|TOP|FRONT|BACK|BOTTOM|LEFT|PRT_CSYS|DEF_CSYS|SOLID|NOTE_\d+|ANNOT)",
    re.I,
)


def _decode_creo_note_str(raw: bytes) -> str:
    """Creo #Notes 문자열 바이트 디코딩 (UTF-8 마커 \\xe8 처리)."""
    if raw.startswith(b"\xe8"):
        raw = raw[1:]
    txt = raw.decode("utf-8", errors="ignore")
    txt = re.sub(r"[\x00-\x1f\x7f]+", " ", txt).strip()
    return txt


def _extract_creo_annotation_notes(data: bytes) -> List[Dict]:
    """Creo .prt 바이너리의 data(ae_sf_data) + #Notes(Sld_Notes)에서 사용자 3D 주석(텍스트 + 3D 좌표) 추출.
    시스템 자동 홀 콜아웃 노트(Note_0: SCREW_SIZE/THREAD_SERIES 등)는 철저히 제외.
    """
    ae_ids: set = set()
    ae_names: set = set()
    idx_ae = data.find(b"data(ae_sf_data)")
    if idx_ae >= 0:
        ae_end = data.find(b"#DwgData", idx_ae)
        if ae_end < 0:
            ae_end = min(len(data), idx_ae + 20000)
        ae_blk = data[idx_ae:ae_end]
        # 첫 번째 AE 레코드 (풀 키-값 형식)
        for m_ae in re.finditer(
            rb"AE_Name\x00([^\x00]{1,40})\x00.{0,60}?AE_Id\x00", ae_blk, re.S
        ):
            nm_ae = _decode_creo_note_str(m_ae.group(1)).upper()
            p_id = m_ae.end()
            if p_id < len(ae_blk):
                try:
                    _, id_b, p_after = _read_creo_varint(ae_blk, p_id)
                except Exception:
                    continue
                tail = ae_blk[p_after : p_after + 100]
                if b"AE_Type\x00\x80\xdb" in tail:
                    m_tp = re.search(rb"Annot_Type\x00(.)", tail, re.S)
                    if m_tp and m_tp.group(1) == b"\x44":
                        ae_ids.add(id_b)
                        if nm_ae:
                            ae_names.add(nm_ae)
        # 후속 AE 레코드 (압축 형식: \xf6\xe3 <name>\x00 \xe3\xe2 <id_varint> \x80\xdb ... \x44)
        for m_ae2 in re.finditer(rb"\xf6\xe3([^\x00]{1,40})\x00\xe3\xe2", ae_blk):
            nm_ae = _decode_creo_note_str(m_ae2.group(1)).upper()
            p_id = m_ae2.end()
            if p_id >= len(ae_blk):
                continue
            try:
                _, id_b, p_after = _read_creo_varint(ae_blk, p_id)
            except Exception:
                continue
            if ae_blk[p_after : p_after + 2] == b"\x80\xdb":
                tail2 = ae_blk[p_after + 2 : p_after + 18]
                if b"\x44" in tail2:
                    ae_ids.add(id_b)
                    if nm_ae:
                        ae_names.add(nm_ae)

    idx_n = data.find(b"#Notes\n")
    if idx_n < 0:
        idx_n = data.find(b"#Notes")
    if idx_n < 0:
        return []
    m_end = re.search(rb"\n#[A-Za-z]", data[idx_n + 6 :])
    n_end = (idx_n + 6 + m_end.start()) if m_end else min(len(data), idx_n + 40000)
    n_blk = data[idx_n:n_end]

    hdrs = list(re.finditer(rb"(?:\xe0\x0aname\x00(?:\xf1)?|\xe3\xe2\xe2)([A-Za-z0-9_\-]{1,40})\x00", n_blk))
    if not hdrs:
        return []

    sys_kw = (
        b"THREAD_SERIES", b"STD_HOLE_TYPE", b"VAR_THREAD", b"DRILL_DEPTH",
        b"SCREW_SIZE", b"METRIC_SIZE", b"PATTERN_NO", b"DRILL (",
    )
    notes_out: List[Dict] = []
    for hi, hm in enumerate(hdrs):
        note_nm = hm.group(1).decode("ascii", errors="ignore").strip()
        s_off = hm.start()
        e_off = hdrs[hi + 1].start() if (hi + 1) < len(hdrs) else len(n_blk)
        chunk = n_blk[s_off:e_off]

        # 시스템 자동 홀 콜아웃 노트 제외
        if any(kw in chunk for kw in sys_kw):
            continue
        if ae_ids:
            has_ae_ref = any((b"\x80\xdb" + id_b) in chunk for id_b in ae_ids)
            if not has_ae_ref and note_nm.upper() not in ae_names:
                continue

        # 텍스트 추출 (풀 형식 vs 압축 형식)
        txts: List[str] = []
        tv_idx = chunk.find(b"text_value\x00")
        if tv_idx >= 0:
            p_tx = tv_idx + len(b"text_value\x00")
            z_tx = chunk.find(b"\x00", p_tx)
            if z_tx > p_tx:
                t0 = _decode_creo_note_str(chunk[p_tx:z_tx])
                if t0:
                    txts.append(t0)
            end_arr = chunk.find(b"note_ldr", z_tx if z_tx > 0 else p_tx)
            if end_arr < 0:
                end_arr = len(chunk)
            sub_arr = chunk[(z_tx + 1) if z_tx > 0 else p_tx : end_arr]
            for m_t in re.finditer(rb"\xf7.\x12([^\x00]{1,64})\x00", sub_arr):
                ti = _decode_creo_note_str(m_t.group(1))
                if ti:
                    txts.append(ti)
        else:
            fb_idx = chunk.find(b"\xfb\xe2\xf7")
            if fb_idx >= 0:
                stop_idx = chunk.find(b"\xf5\xeb", fb_idx)
                if stop_idx < 0:
                    stop_idx = chunk.find(b"\x10\x10\xe3", fb_idx)
                if stop_idx < 0:
                    stop_idx = len(chunk)
                sub_arr = chunk[fb_idx:stop_idx]
                for m_t in re.finditer(rb"\x12([^\x00]{1,64})\x00", sub_arr):
                    ti = _decode_creo_note_str(m_t.group(1))
                    if ti:
                        txts.append(ti)
        txt = "\n".join(txts).strip()
        if not txt:
            continue
        if re.match(r"^M\d+\s*[xX]\s*[\d.]+\s*ISO", txt, re.I):
            continue

        # 3D 부착 좌표 point_creo 추출
        pt_creo: Optional[np.ndarray] = None
        pt_idx = chunk.find(b"point\x00\xf8\x03")
        if pt_idx >= 0:
            bp = pt_idx + len(b"point\x00\xf8\x03")
            vals: List[float] = []
            for _ in range(3):
                v, bp = _decode_creo_double(chunk, bp)
                if v is None or not math.isfinite(v) or abs(v) > 50000.0:
                    vals = []
                    break
                vals.append(float(v))
            if len(vals) == 3:
                pt_creo = np.array(vals, dtype=np.float64)
        else:
            priv_pos = chunk.find(b"\xeb\x20\x00\x00\x00")
            if priv_pos < 0:
                priv_pos = chunk.find(b"private_attribute\x00")
            if priv_pos > 0:
                att_start = chunk.find(b"\xe3\x00\xe3")
                lo_scan = max((att_start + 3) if att_start >= 0 else 0, priv_pos - 32)
                for p0 in range(lo_scan, priv_pos):
                    bp = p0
                    vals = []
                    ok = True
                    for _ in range(3):
                        v, bp = _decode_creo_double(chunk, bp)
                        if v is None or not math.isfinite(v) or abs(v) > 50000.0:
                            ok = False
                            break
                        vals.append(float(v))
                    if ok and bp in (priv_pos, priv_pos - 2):
                        # view_id 바로 뒤에서 시작하는 유효한 3좌표 우선 채택
                        pt_creo = np.array(vals, dtype=np.float64)
                        if bp == priv_pos:
                            break

        if not ae_ids and pt_creo is None:
            continue
        notes_out.append({
            "name": note_nm,
            "text": txt,
            "point_creo": pt_creo,
        })
    return notes_out


def _extract_creo_hole_bboxes(data: bytes) -> List[Dict]:
    """Creo .prt #FeatDefs 내 홀 피처 원본(미절단) BBox와 118° 날끝 플래그 추출.
    Creo는 동일 홀 피처에 원본 툴 바디 BBox와 불리언 절단 B-Rep BBox를 쌍으로 저장하므로,
    85바이트 이내 연속 BBox 중 최대 치수 BBox(원본 설계 깊이)를 채택한다.
    """
    s_fd = data.find(b"#FeatDefs")
    e_fd = data.find(b"#DwgData", s_fd) if s_fd >= 0 else len(data)
    if s_fd < 0:
        s_fd, e_fd = 0, len(data)
    sub = data[s_fd:e_fd]
    hits = [m.start() for m in re.finditer(rb"\xe3\xf5\x96\x92\x62", sub)]
    raw_bbs: List[Tuple[int, np.ndarray, np.ndarray]] = []
    for off in hits:
        bp = off + 5
        vals: List[float] = []
        ok = True
        for _ in range(6):
            v, bp = _decode_creo_double(sub, bp)
            if v is None or not math.isfinite(v) or abs(v) > 50000.0:
                ok = False
                break
            vals.append(float(v))
        if ok:
            mx = np.array(vals[:3], dtype=np.float64)
            mn = np.array(vals[3:], dtype=np.float64)
            if np.all(mx >= mn - 0.05):
                raw_bbs.append((off, mn, mx))

    feats: List[Dict] = []
    i = 0
    while i < len(raw_bbs):
        grp = [raw_bbs[i]]
        j = i + 1
        while j < len(raw_bbs) and raw_bbs[j][0] - grp[-1][0] <= 85:
            grp.append(raw_bbs[j])
            j += 1
        off, mn, mx = max(grp, key=lambda x: float(np.max(x[2] - x[1])))
        sz = mx - mn
        order = np.argsort(sz)
        d0, d1, d2 = float(sz[order[0]]), float(sz[order[1]]), float(sz[order[2]])
        ax_idx: Optional[int] = None
        dia: float = 0.0
        if 1.5 <= d0 <= 55.0 and abs(d0 - d1) <= 0.35:
            ax_idx = int(order[2])
            dia = 0.5 * (d0 + d1)
        elif 1.5 <= d1 <= 55.0 and abs(d1 - d2) <= 0.35 and d0 >= 1.0:
            ax_idx = int(order[0])
            dia = 0.5 * (d1 + d2)
        if ax_idx is not None:
            win = sub[max(0, off - 400) : off]
            has_118 = False
            for k in range(0, max(0, len(win) - 3)):
                dv, _ = _decode_creo_double(win, k)
                if dv is not None and abs(abs(dv) - 118.0) < 0.1:
                    has_118 = True
                    break
            feats.append({
                "mn": mn,
                "mx": mx,
                "ax_idx": ax_idx,
                "dia": dia,
                "has_118": has_118,
            })
        i = j
    return feats


def _build_prt_hole_bboxes_uvw(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    prt_meta: Dict,
) -> List[Tuple[np.ndarray, np.ndarray, int, float, bool]]:
    """Creo .prt 홀 원본 BBox를 매니폴드 로컬 (u, v, w) 좌표계로 변환."""
    raw_hbs: List[Dict] = list(prt_meta.get("hole_bboxes", []))
    if not raw_hbs:
        return []
    W, H, D = dims
    ext = [g for g in groups if g.entry_face != "INTERNAL" and g.segs]

    def _xform_bb(mn: np.ndarray, mx: np.ndarray, cfg: Tuple[int, int, int, float, float, float]) -> Tuple[np.ndarray, np.ndarray]:
        sx, sy, sz, ox, oy, oz = cfg
        pts = [mn, mx]
        xs = [(W - (p[0] - ox)) if sx < 0 else (p[0] - ox) for p in pts]
        ys = [(H - (p[1] - oy)) if sy < 0 else (p[1] - oy) for p in pts]
        zs = [(D - (p[2] - oz)) if sz < 0 else (p[2] - oz) for p in pts]
        lo = np.array([min(xs), min(ys), min(zs)], dtype=np.float64)
        hi = np.array([max(xs), max(ys), max(zs)], dtype=np.float64)
        return lo, hi

    def _score_cfg(cfg: Tuple[int, int, int, float, float, float]) -> int:
        if not ext:
            return 0
        hits = 0
        tfs = [(_xform_bb(hb["mn"], hb["mx"], cfg), hb["ax_idx"], hb["dia"]) for hb in raw_hbs]
        for g in ext:
            ax_g = int(np.argmax(np.abs(g.axis)))
            core_d = min(s.dia for s in g.segs)
            for (lo, hi), ax_f, dia in tfs:
                if ax_f != ax_g or abs(dia - core_d) > 0.6:
                    continue
                mid = 0.5 * (lo + hi)
                diff = mid - g.anchor
                diff[ax_g] = 0.0
                if float(np.linalg.norm(diff)) <= 1.2:
                    hits += 1
                    break
        return hits

    if prt_meta.get("creo_xform"):
        best_cfg = tuple(prt_meta["creo_xform"])
    else:
        pref_cfgs = [
            (-1, 1, 1, 0.0, -H, -D),
            (1, -1, -1, 0.0, 0.0, 0.0),
            (1, 1, 1, 0.0, 0.0, 0.0),
        ]
        best_cfg = pref_cfgs[0]
        best_sc = -1
        for cfg in pref_cfgs:
            sc = _score_cfg(cfg)
            if sc > best_sc:
                best_sc = sc
                best_cfg = cfg
        if best_sc > 0:
            prt_meta["creo_xform"] = best_cfg

    out: List[Tuple[np.ndarray, np.ndarray, int, float, bool]] = []
    for hb in raw_hbs:
        lo, hi = _xform_bb(hb["mn"], hb["mx"], best_cfg)
        out.append((lo, hi, int(hb["ax_idx"]), float(hb["dia"]), bool(hb["has_118"])))
    return out


def _resolve_prt_hole_depth_for_face(
    g: FeatureGroup,
    fn: str,
    target_core_d: float,
    step_cyl_depth: float,
    dims: Tuple[float, float, float],
    prt_hole_bboxes_uvw: List[Tuple[np.ndarray, np.ndarray, int, float, bool]],
) -> Optional[Tuple[bool, float]]:
    """PRT 원본 BBox 기반 홀 관통 여부 및 실제 설계 깊이 산출 (118° 날끝/어깨 자동 판별).
    반환: (is_thru, depth_mm) 또는 None
    """
    if not prt_hole_bboxes_uvw or fn == "INTERNAL" or not g.segs:
        return None
    ax_g = int(np.argmax(np.abs(g.axis)))
    dim_ax = float(dims[ax_g])
    cands: List[Tuple[bool, float, float, bool]] = []
    for lo, hi, ax_f, dia, has_118 in prt_hole_bboxes_uvw:
        if ax_f != ax_g or abs(dia - target_core_d) > 0.6:
            continue
        mid = 0.5 * (lo + hi)
        diff = mid - g.anchor
        diff[ax_g] = 0.0
        if float(np.linalg.norm(diff)) > 1.2:
            continue
        span_lo, span_hi = float(lo[ax_g]), float(hi[ax_g])
        cl_lo, cl_hi = max(0.0, span_lo), min(dim_ax, span_hi)
        if fn in ("LEFT", "TOP", "FRONT"):
            if span_lo > 1.5 or cl_hi <= 1.0:
                continue
            d_prt = cl_hi
        else:
            if span_hi < dim_ax - 1.5 or (dim_ax - cl_lo) <= 1.0:
                continue
            d_prt = dim_ax - cl_lo
        is_thru = (cl_lo <= 0.5 and cl_hi >= dim_ax - 0.5)
        cands.append((is_thru, d_prt, dia, has_118))
    if not cands:
        return None

    is_thru, d_prt, dia, has_118 = max(cands, key=lambda x: (x[0], x[1]))
    if is_thru:
        return (True, dim_ax)
    if not has_118:
        return (False, d_prt)

    tip_h = 0.5 * dia / math.tan(math.radians(59.0))
    d_sh = d_prt - tip_h
    err_tip = abs(d_prt - round(d_prt))
    err_sh = abs(d_sh - round(d_sh))
    if err_sh < 0.08 and err_tip > 0.12:
        return (False, float(round(d_sh)))
    if err_tip < 0.08 and err_sh > 0.12:
        return (False, float(round(d_prt)))
    if err_tip < 0.08 and err_sh < 0.08:
        if abs(step_cyl_depth - round(d_sh)) <= 0.15:
            return (False, float(round(d_sh)))
        return (False, float(round(d_prt)))
    if err_sh + 0.05 < err_tip:
        return (False, d_sh)
    return (False, d_prt)


def parse_creo_prt_metadata(prt_path: Optional[Path]) -> Dict:
    """Creo .prt 바이너리에서 가공홀/캐비티 파일명, font3d 각인, 모델트리 사용자 지정 피처명, 3D 주석(#Notes), 홀 원본 BBox 추출."""
    if prt_path is None or not prt_path.exists():
        return {"prt_path": None, "hole_files": [], "font3d_texts": [], "named_features": [], "annotation_notes": [], "hole_bboxes": []}
    try:
        data = prt_path.read_bytes()
    except Exception:
        return {"prt_path": str(prt_path), "hole_files": [], "font3d_texts": [], "named_features": [], "annotation_notes": [], "hole_bboxes": []}

    hole_files: List[str] = []
    for m in re.finditer(rb"\xf7.\x01\x00([A-Za-z0-9_\-\./() ]{2,40})\x00\xe3(S2D\d{4})?", data):
        nm = m.group(1).decode("ascii", errors="ignore").strip()
        if not nm or nm.upper().startswith("S2D") or nm.lower() in ("name", "attributes", "info"):
            continue
        if re.fullmatch(r"SEC_\d+", nm, flags=re.I):
            continue
        hole_files.append(nm)

    font3d_texts: List[str] = []
    seen_f = set()
    for m in re.finditer(rb"font3d", data):
        chunk = data[max(0, m.start() - 40) : m.start()]
        if b"font_name" in chunk:
            continue
        m2 = re.search(rb"\x00R([A-Za-z0-9_\-\.\s]{1,20})\x00", chunk)
        if not m2:
            m2 = re.search(rb"R([A-Za-z0-9_\-\.]{1,20})\x00", chunk)
        if m2:
            tx = m2.group(1).decode("ascii", errors="ignore").strip().upper()
            if tx and tx not in seen_f:
                seen_f.add(tx)
                font3d_texts.append(tx)

    # 모델트리 사용자 지정 피처명 (names_table type=0x03) + 3D BBox + 스케치명 + SCREW_SIZE 추출
    named_features: List[Dict] = []
    idx_nt = data.find(b"names_table\x00")
    if idx_nt >= 0:
        raw_named: List[Tuple[int, bytes, str]] = []
        p_id = data.find(b"\xe0\x01id\x00", idx_nt, idx_nt + 60)
        if p_id >= 0:
            try:
                pos = p_id + 5
                fid0, fid0_b, pos = _read_creo_varint(data, pos)
                if data[pos : pos + 7] == b"\xe0\x01type\x00":
                    pos += 7
                    t0 = data[pos]; pos += 1
                    if data[pos : pos + 7] == b"\xe0\x0aname\x00":
                        pos += 7
                        z0 = data.index(b"\x00", pos)
                        nm0 = data[pos:z0].decode("ascii", errors="ignore").strip(); pos = z0 + 1
                        if data[pos : pos + 7] == b"\xe0\x09attr\x00":
                            pos += 8
                        if t0 == 3 and nm0:
                            raw_named.append((fid0, fid0_b, nm0))
                        if data[pos : pos + 3] == b"\xf1\xf7\x02":
                            pos += 3
                        while pos < min(len(data), idx_nt + 6000) and data[pos] == 0xE3:
                            pos += 1
                            fid, fid_b, pos = _read_creo_varint(data, pos)
                            tp = data[pos]; pos += 1
                            z = data.index(b"\x00", pos)
                            nm = data[pos:z].decode("ascii", errors="ignore").strip(); pos = z + 1
                            pos += 1  # attr
                            if tp == 3 and nm:
                                raw_named.append((fid, fid_b, nm))
                            elif tp != 5:
                                break
            except Exception:
                pass

        feat_hdr_prefixes = [
            b"\xe2\x00\x18\xe5\xe2\x18\x18\x18\xe3",
            b"\xf1\xf7\x80\xe3\xe3",
        ]
        for fid, fid_b, nm in raw_named:
            if (len(nm) < 1) or (len(nm) == 1 and not nm.isalpha()) or _CREO_AUTO_NAME_RE.match(nm):
                continue
            # 피처 본문 레코드 위치 탐색
            rec_pos = -1
            for pfx in feat_hdr_prefixes:
                rp = data.find(pfx + fid_b)
                if rp >= 0:
                    rec_pos = rp
                    break
            sketch_nm = ""
            bbox_creo = None
            screw_sz = ""
            if rec_pos >= 0:
                win = data[rec_pos : rec_pos + 1600]
                m_sk = re.search(rb"\xf7.\x01\x00([A-Za-z0-9_\-\./() ]{2,40})\x00\xe3(S2D\d{4})?", win)
                if m_sk:
                    cand_sk = m_sk.group(1).decode("ascii", errors="ignore").strip()
                    if cand_sk and not cand_sk.upper().startswith("S2D"):
                        sketch_nm = cand_sk
                bb_idx = win.find(b"\xe3\xf5\x96\x92\x62")
                if bb_idx >= 0:
                    bp = bb_idx + 5
                    vals: List[float] = []
                    for _ in range(6):
                        v, bp = _decode_creo_double(win, bp)
                        if v is None:
                            break
                        vals.append(v)
                    if len(vals) == 6:
                        mx_c = np.array([vals[0], vals[1], vals[2]], dtype=np.float64)
                        mn_c = np.array([vals[3], vals[4], vals[5]], dtype=np.float64)
                        if np.all(mx_c >= mn_c - 0.1):
                            bbox_creo = (mn_c, mx_c)
            # SCREW_SIZE 파라미터(M10x.75 등) 탐색: \xe3 <fid_b> ... SCREW_SIZE ... M\d+
            for m_ss in re.finditer(rb"SCREW_SIZE", data[: max(0, idx_nt + 200000)]):
                pre_ss = data[max(0, m_ss.start() - 180) : m_ss.start()]
                if (b"\xe3" + fid_b) in pre_ss:
                    post_ss = data[m_ss.start() : m_ss.start() + 60]
                    m_sz = re.search(rb"(M\d{1,2})\s*[xX]", post_ss)
                    if m_sz:
                        screw_sz = m_sz.group(1).decode("ascii")
                        break
            named_features.append({
                "id": fid,
                "name": nm,
                "sketch": sketch_nm,
                "bbox_creo": bbox_creo,
                "screw_size": screw_sz,
            })

    annotation_notes = _extract_creo_annotation_notes(data)
    hole_bboxes = _extract_creo_hole_bboxes(data)

    return {
        "prt_path": str(prt_path),
        "hole_files": hole_files,
        "font3d_texts": font3d_texts,
        "named_features": named_features,
        "annotation_notes": annotation_notes,
        "hole_bboxes": hole_bboxes,
    }


def _match_sig_score(
    dias: List[float],
    sig_ranges: List[Tuple[float, float]],
    forbid_ranges: Optional[List[Tuple[float, float]]] = None,
) -> float:
    """그룹 직경 목록과 시그니처 직경 구간 목록 간 일치 점수 (미일치·금지직경 포함 시 음수)."""
    if forbid_ranges:
        for lo, hi in forbid_ranges:
            if any(lo <= d <= hi for d in dias):
                return -1.0
    hits = 0
    for lo, hi in sig_ranges:
        if any(lo <= d <= hi for d in dias):
            hits += 1
    if hits == 0:
        return -1.0
    frac = hits / len(sig_ranges)
    if len(sig_ranges) >= 4 and hits < max(3, len(sig_ranges) - 1):
        return -1.0
    if len(sig_ranges) in (2, 3) and hits < len(sig_ranges):
        return -1.0
    return frac * 100.0 + hits * 10.0 - abs(len(dias) - len(sig_ranges)) * 1.5


def _check_sun_body_len(g: FeatureGroup, dims: Tuple[float, float, float], sun_entry: Dict) -> bool:
    """T-3A(>=44mm) vs T-5A(<44mm) 깊이 판별 및 상부 보어 길이 기반 2/3포트(5A-2/2A-3 등) 판별."""
    ub_rng = sun_entry.get("upper_bore_dia")
    ub_min = sun_entry.get("upper_bore_min_len")
    ub_max = sun_entry.get("upper_bore_max_len")
    bmin = sun_entry.get("body_len_min")
    bmax = sun_entry.get("body_len_max")
    if ub_rng is None and bmin is None and bmax is None:
        return True
    segs_d = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
        d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
        segs_d.append((min(d0, d1), max(d0, d1), s.dia))
    segs_d.sort(key=lambda x: (x[0], -x[2]))

    if ub_rng is not None and (ub_min is not None or ub_max is not None):
        ub_segs = [(d0, d1) for d0, d1, dia in segs_d if float(ub_rng[0]) <= dia <= float(ub_rng[1])]
        ub_len = (max(d1 for _, d1 in ub_segs) - min(d0 for d0, _ in ub_segs)) if ub_segs else 0.0
        if ub_min is not None and ub_len < float(ub_min):
            return False
        if ub_max is not None and ub_len > float(ub_max):
            return False

    if bmin is not None or bmax is not None:
        da_rng = sun_entry.get("datum_a_range")
        ref_rng = sun_entry.get("body_ref_dia")
        if da_rng and ref_rng:
            da_starts = [d0 for d0, _, dia in segs_d if da_rng[0] <= dia <= da_rng[1]]
            ref_ends = [d1 for _, d1, dia in segs_d if ref_rng[0] <= dia <= ref_rng[1]]
            if da_starts and ref_ends:
                blen = max(ref_ends) - min(da_starts)
                if bmin is not None and blen < float(bmin):
                    return False
                if bmax is not None and blen >= float(bmax):
                    return False
    return True


def _measure_sun_ls(
    g: FeatureGroup,
    dims: Tuple[float, float, float],
    sun_entry: Dict,
) -> Tuple[bool, float]:
    """Sun/Winner A시리즈 캐비티 L.S.(Locating Shoulder) 기준면 깊이 실측.
    L.S. 기준면 = 내부 Datum-A 가이드 보어 직상단 어깨면(0.4~0.7mm 진입 챔퍼 직전 단차 끝점).
    """
    da_lo, da_hi = float(sun_entry["datum_a_range"][0]), float(sun_entry["datum_a_range"][1])
    if g.entry_face == "INTERNAL" or not g.segs:
        return False, 0.0
    segs_d = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
        d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
        segs_d.append((min(d0, d1), max(d0, d1), s.dia))
    segs_d.sort(key=lambda x: (x[0], -x[2]))
    idx_da = next((i for i, (_, _, dia) in enumerate(segs_d) if da_lo <= dia <= da_hi), None)
    if idx_da is None:
        return False, 0.0
    if idx_da == 0:
        return True, 0.0
    prev = segs_d[idx_da - 1]
    d_ls = prev[1]
    # 예외(41020 RD16A): Datum-A 직전 0.8mm 얇은 단차 위에 더 큰 카운터보어(Ø45×6L)가 이어진 경우
    if idx_da >= 2 and (prev[1] - prev[0]) <= 0.95:
        prev2 = segs_d[idx_da - 2]
        if (prev[0] - prev2[1]) <= 0.1 and prev2[2] > prev[2] + 2.0:
            d_ls = prev2[1]
    if d_ls < 0.35:
        return True, 0.0
    return True, d_ls


def _group_total_len_and_core(g: FeatureGroup) -> Tuple[float, float]:
    ts = []
    for s in g.segs:
        ts.append(float(np.dot(s.p0 - g.anchor, g.axis)))
        ts.append(float(np.dot(s.p1 - g.anchor, g.axis)))
    tot_l = max(ts) - min(ts) if ts else 0.0
    core_d = min((s.dia for s in g.segs), default=0.0)
    return tot_l, core_d


def _depth_from_face_3d(pt: np.ndarray, fn: str, dims: Tuple[float, float, float]) -> float:
    W, H, D = dims
    if fn == "FRONT":  return float(pt[2])
    if fn == "BACK":   return D - float(pt[2])
    if fn == "TOP":    return float(pt[1])
    if fn == "BOTTOM": return H - float(pt[1])
    if fn == "LEFT":   return float(pt[0])
    if fn == "RIGHT":  return W - float(pt[0])
    return 0.0


def _fmt_ls_val(v: float) -> str:
    if 0.40 <= v <= 0.65:
        return "0.5"
    if abs(v - round(v)) < 0.08:
        return f"{round(v):.0f}"
    r1 = round(v, 1)
    if abs(v - r1) < 0.025:
        return f"{r1:.1f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _measure_cavity_ls(g: FeatureGroup, dims: Tuple[float, float, float]) -> Tuple[Optional[float], Optional[Tuple[float, float, float]]]:
    """3D STEP 세그먼트에서 진입면 LS 스팟페이스/카운터보어 깊이 직접 계측.
    반환: (ls_depth, outer_deep_cb=(dia, len, inner_ls) or None)
    """
    if g.entry_face == "INTERNAL" or not g.segs:
        return None, None
    segs_d = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
        d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
        segs_d.append((min(d0, d1), max(d0, d1), s.dia))
    segs_d.sort(key=lambda x: (x[0], -x[2]))
    d0_f, d1_f, dia_f = segs_d[0]
    if d0_f > 0.15 or len(segs_d) < 2:
        return None, None
    d0_n, d1_n, dia_n = segs_d[1]
    if dia_f <= dia_n + 2.0:
        return None, None
    ls = d1_f - d0_f
    if ls < 0.25:
        return None, None
    # 깊은 카운터보어(>=10mm) 바로 뒤에 얇은 스팟페이스(0.3~2.5mm)가 이어지는 경우 (예: CAV-3M: Ø48×15L + Ø40×0.5L)
    if ls >= 10.0 and abs(d0_n - d1_f) <= 0.5:
        ls2 = d1_n - d0_n
        if 0.3 <= ls2 <= 2.5:
            return ls2, (dia_f, ls, ls2)
    # 깊은 단일 카운터보어 스팟페이스 (예: LS11A: Ø32×22.0L)
    if ls >= 10.0:
        return ls, None
    return ls, None


def _map_jis_oring_name(d_out: float, dep: float) -> str:
    if JIS_ORING_DB:
        for ent in JIS_ORING_DB:
            if ent["d_out_min"] <= d_out <= ent["d_out_max"] and ent["dep_min"] <= dep <= ent["dep_max"]:
                return str(ent["name"])
        # 깊이만 약간 벗어난 경우 외경 매칭 허용 (P18~P38)
        for ent in JIS_ORING_DB:
            if ent["d_out_min"] <= d_out <= ent["d_out_max"] and d_out >= 22.0:
                return str(ent["name"])
        return ""
    if 9.6 <= d_out <= 10.6 and 1.0 <= dep <= 1.8:
        return "P7"
    if 11.5 <= d_out <= 12.6 and 1.1 <= dep <= 1.8:
        return "P9"
    if 12.7 <= d_out <= 13.8 and 1.1 <= dep <= 1.8:
        return "P10"
    if 15.5 <= d_out <= 17.0 and 1.3 <= dep <= 2.3:
        return "P12"
    if 17.5 <= d_out <= 19.2 and 1.3 <= dep <= 2.4:
        return "P14"
    if 23.0 <= d_out <= 25.2:
        return "P18"
    if 25.3 <= d_out <= 26.9:
        return "P22"
    if 27.0 <= d_out <= 29.0:
        return "P22A"
    if 29.2 <= d_out <= 31.2:
        return "P24"
    if 31.5 <= d_out <= 33.4:
        return "P26"
    if 33.5 <= d_out <= 34.9:
        return "P28"
    if 35.0 <= d_out <= 36.8:
        return "P30"
    if 37.0 <= d_out <= 39.2:
        return "P32"
    if 39.3 <= d_out <= 41.5:
        return "P34"
    if 41.6 <= d_out <= 43.8:
        return "P36"
    if 43.9 <= d_out <= 46.2:
        return "P38"
    return ""


def _detect_face_oring(g: FeatureGroup, dims: Tuple[float, float, float]) -> Optional[Tuple[str, float, float]]:
    """진입면(d0 <= 0.15) 동심 면 오링홈(P9/P10/P12/P18/P22A/P24/P26/P32/P34) 자동 인식.
    2단 동심 원통(깊이 1.1~4.0mm) 및 단일 얕은 포켓(경사드릴 진입, 깊이 1.1~3.5mm) 모두 지원.
    반환: (jis_name, outer_dia, depth) 또는 None
    """
    if g.entry_face == "INTERNAL" or not g.segs:
        return None
    entry_segs = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
        d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
        if min(d0, d1) <= 0.15:
            entry_segs.append((max(d0, d1) - min(d0, d1), s.dia))
    if not entry_segs:
        return None
    if len(entry_segs) >= 2:
        for i in range(len(entry_segs)):
            for j in range(i + 1, len(entry_segs)):
                la, da = entry_segs[i]
                lb, db = entry_segs[j]
                if 1.1 <= la <= 4.0 and abs(la - lb) <= 0.4:
                    d_out, d_in = max(da, db), min(da, db)
                    if 2.0 <= d_out - d_in <= 13.0:
                        dep = 0.5 * (la + lb)
                        p_name = _map_jis_oring_name(d_out, dep)
                        if p_name:
                            return (p_name, d_out, dep)
    # 단일 얕은 포켓 원통(경사드릴 진입용: P22A Ø28×2.7L, P9 Ø12×1.4L 등)
    if len(g.segs) == 1 and len(entry_segs) == 1:
        la, da = entry_segs[0]
        if 1.1 <= la <= 3.5:
            p_name = _map_jis_oring_name(da, la)
            if p_name:
                return (p_name, da, la)
    return None


def _smart_drill_depth(
    g: FeatureGroup,
    dims: Tuple[float, float, float],
    cone_segs: List[ConeSeg],
) -> float:
    """블라인드 홀 깊이 산출: 118° 드릴 날끝(콘 끝)이 정수이고 원통 끝이 비정수면 날끝 기준 채택!"""
    max_d_cyl = 0.0
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
        d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
        max_d_cyl = max(max_d_cyl, d0, d1)
    if g.thru or not cone_segs:
        return max_d_cyl
    core_d = min((s.dia for s in g.segs), default=0.0)
    max_d_cone = max_d_cyl
    for cn in cone_segs:
        if abs(float(np.dot(cn.axis, g.axis))) < 0.995:
            continue
        wv = cn.p0 - g.anchor
        if float(np.linalg.norm(wv - np.dot(wv, g.axis) * g.axis)) > 0.45:
            continue
        if min(cn.r0, cn.r1) <= 0.25 and 45.0 <= cn.semi_deg <= 70.0:
            dc0 = _depth_from_face_3d(cn.p0, g.entry_face, dims)
            dc1 = _depth_from_face_3d(cn.p1, g.entry_face, dims)
            lo_c, hi_c = min(dc0, dc1), max(dc0, dc1)
            if lo_c <= max_d_cyl + 0.35 and (hi_c - max_d_cyl) <= 0.45 * core_d + 0.5:
                max_d_cone = max(max_d_cone, hi_c)
    if max_d_cone > max_d_cyl + 0.3:
        if abs(max_d_cone - round(max_d_cone)) < 0.08 and abs(max_d_cyl - round(max_d_cyl)) > 0.12:
            return max_d_cone
    return max_d_cyl


def _oblique_axis_extents(
    ob: FeatureGroup,
    cone_segs: List[ConeSeg],
) -> Tuple[np.ndarray, float, float, float, float, bool, bool]:
    """경사드릴 축상 원통/원뿔 끝점 및 양단 드릴 날끝 여부 산출."""
    ax = ob.axis
    p_ref = ob.segs[0].p0
    ts_cyl = [float(np.dot(pt - p_ref, ax)) for s in ob.segs for pt in (s.p0, s.p1)]
    t_cyl_lo, t_cyl_hi = min(ts_cyl), max(ts_cyl)
    t_all_lo, t_all_hi = t_cyl_lo, t_cyl_hi
    tip_lo, tip_hi = False, False
    for cn in cone_segs:
        if abs(float(np.dot(cn.axis, ax))) <= 0.995:
            continue
        w = cn.p0 - p_ref
        if float(np.linalg.norm(w - np.dot(w, ax) * ax)) >= 0.45:
            continue
        tc0 = float(np.dot(cn.p0 - p_ref, ax))
        tc1 = float(np.dot(cn.p1 - p_ref, ax))
        lo_c, hi_c = min(tc0, tc1), max(tc0, tc1)
        if lo_c < t_cyl_lo - 0.1:
            tip_lo = True
        if hi_c > t_cyl_hi + 0.1:
            tip_hi = True
        t_all_lo = min(t_all_lo, lo_c)
        t_all_hi = max(t_all_hi, hi_c)
    return p_ref, t_cyl_lo, t_cyl_hi, t_all_lo, t_all_hi, tip_lo, tip_hi


def _oblique_angle_for_face(axis: np.ndarray, face: str) -> float:
    """진입 외곽면 표면 기준 예각(0° < ang < 90°)."""
    n_out = VIEW_OUT_NORMAL[face]
    return math.degrees(math.asin(min(1.0, abs(float(np.dot(axis, n_out))))))


def _ray_face_intersection(
    p_ref: np.ndarray,
    axis: np.ndarray,
    face: str,
    dims: Tuple[float, float, float],
) -> Optional[Tuple[float, np.ndarray]]:
    """경사 축선과 외곽면 평면의 교점 (t_face, p_face)."""
    W, H, D = dims
    face_map = {
        "LEFT":   (0, 0.0),
        "RIGHT":  (0, W),
        "TOP":    (1, 0.0),
        "BOTTOM": (1, H),
        "FRONT":  (2, 0.0),
        "BACK":   (2, D),
    }
    if face not in face_map:
        return None
    ci, pv = face_map[face]
    denom = float(axis[ci])
    if abs(denom) < 0.15:
        return None
    t_face = (pv - float(p_ref[ci])) / denom
    p_face = p_ref + t_face * axis
    if -5.0 <= p_face[0] <= W + 5.0 and -5.0 <= p_face[1] <= H + 5.0 and -5.0 <= p_face[2] <= D + 5.0:
        return (t_face, p_face)
    return None


def _compute_oblique_depth(
    ob: FeatureGroup,
    t_face: float,
    p_face: np.ndarray,
    parent_eg: Optional[FeatureGroup],
    ext_groups: List[FeatureGroup],
    cone_segs: List[ConeSeg],
) -> float:
    """진입면 교점 p_face 기준 실가공 깊이 L 산출."""
    p_ref, t_cyl_lo, t_cyl_hi, t_all_lo, t_all_hi, tip_lo, tip_hi = _oblique_axis_extents(ob, cone_segs)
    ax = ob.axis
    ob_dia = max((s.dia for s in ob.segs), default=0.0)
    if abs(t_cyl_lo - t_face) >= abs(t_cyl_hi - t_face):
        L_face_cyl = abs(t_cyl_lo - t_face)
        L_face_tip = abs(t_all_lo - t_face)
        far_has_tip = tip_lo
        p_far = p_ref + t_all_lo * ax
    else:
        L_face_cyl = abs(t_cyl_hi - t_face)
        L_face_tip = abs(t_all_hi - t_face)
        far_has_tip = tip_hi
        p_far = p_ref + t_all_hi * ax

    if far_has_tip:
        return L_face_tip

    dir_far = p_far - p_face
    dn = float(np.linalg.norm(dir_far))
    if dn < 1e-6:
        return L_face_cyl
    u_far = dir_far / dn
    best_L = None
    best_d = 999.0
    for eg2 in ext_groups:
        if eg2 is parent_eg or eg2 is ob:
            continue
        for s2 in eg2.segs:
            if s2.dia > 16.0:
                continue
            d_s, _ = _seg_seg_dist_3d(p_far, p_far, s2.p0, s2.p1)
            if d_s <= s2.r + ob_dia * 0.6 + 1.5:
                _, mid_j = _seg_seg_dist_3d(p_face, p_far + 20.0 * u_far, s2.p0, s2.p1)
                L_to_axis = float(np.linalg.norm(mid_j - p_face))
                if L_face_cyl < L_to_axis <= L_face_cyl + 0.55 * s2.dia + 2.5:
                    if d_s < best_d:
                        best_d = d_s
                        best_L = L_to_axis
    return best_L if best_L is not None else L_face_cyl


def _resolve_oblique_drills(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    cone_segs: List[ConeSeg],
) -> None:
    """경사가공(Oblique Drilling) 3유형(A-1 오링홈, A-2 단독 외면, B 캐비티 내부) 자동 분류·바인딩."""
    all_faces = ("LEFT", "RIGHT", "TOP", "BOTTOM", "FRONT", "BACK")
    ext_groups = [g for g in groups if g.entry_face != "INTERNAL" and not any(s.is_oblique for s in g.segs)]
    ob_groups = [g for g in groups if any(s.is_oblique for s in g.segs)]

    for eg in ext_groups:
        eg.linked_obliques = []
    for ob in ob_groups:
        ob.parent_group = None
        ob.oblique_entry_face = ""
        ob.oblique_angle_deg = 0.0
        ob.oblique_depth = 0.0
        ob.oblique_eccentric = False
        ob.oblique_face_pt = None

    def _is_shallow_oring_group(eg: FeatureGroup) -> bool:
        if eg.is_mounting or eg.is_cavity or eg.is_1sh10:
            return False
        if _detect_face_oring(eg, dims) is not None:
            return True
        if not eg.thru:
            max_d = max((max(_depth_from_face_3d(s.p0, eg.entry_face, dims),
                             _depth_from_face_3d(s.p1, eg.entry_face, dims)) for s in eg.segs), default=99.0)
            if max_d <= 4.5:
                return True
        return False

    shallow_groups = [eg for eg in ext_groups if _is_shallow_oring_group(eg)]

    for ob in ob_groups:
        if not ob.segs:
            continue
        p_ref, t_cyl_lo, t_cyl_hi, _, _, _, _ = _oblique_axis_extents(ob, cone_segs)

        # 유형 A-1: 얕은 면 오링홈/스팟페이스 포트 진입 경사드릴
        best_a1 = None
        best_a1_key = (999.0, 999.0)
        for eg in shallow_groups:
            hit_f = _ray_face_intersection(p_ref, ob.axis, eg.entry_face, dims)
            if hit_f is None:
                continue
            t_face, p_face = hit_f
            # 교점이 원통의 진입 측 바깥 또는 인근(<= 5.0mm)에 있어야 함
            near_d = min(abs(t_cyl_lo - t_face), abs(t_cyl_hi - t_face))
            if not ((t_face <= t_cyl_lo + 5.0) or (t_face >= t_cyl_hi - 5.0)) or near_d > 5.0:
                continue
            d_2d = float(np.linalg.norm(p_face - eg.anchor))
            max_r = max((s.r for s in eg.segs), default=0.0)
            if d_2d <= max_r + 2.0:
                key = (round(near_d, 2), round(d_2d, 2))
                if key < best_a1_key:
                    best_a1_key = key
                    best_a1 = (eg, t_face, p_face, d_2d)
        if best_a1 is not None:
            eg, t_face, p_face, d_2d = best_a1
            ob.parent_group = eg
            ob.oblique_entry_face = eg.entry_face
            ob.oblique_face_pt = p_face
            ob.oblique_angle_deg = _oblique_angle_for_face(ob.axis, eg.entry_face)
            ob.oblique_depth = _compute_oblique_depth(ob, t_face, p_face, eg, ext_groups, cone_segs)
            ob.oblique_eccentric = (d_2d > 1.5)
            eg.linked_obliques.append(ob)
            continue

        # 유형 A-2: 외곽면 직접 진입 단독 경사포트 (near <= 1.2mm)
        best_a2 = None
        best_a2_near = 999.0
        for fn in all_faces:
            hit_f = _ray_face_intersection(p_ref, ob.axis, fn, dims)
            if hit_f is None:
                continue
            t_face, p_face = hit_f
            near_d = min(abs(t_cyl_lo - t_face), abs(t_cyl_hi - t_face))
            if ((t_face <= t_cyl_lo + 1.2) or (t_face >= t_cyl_hi - 1.2)) and near_d <= 1.2:
                ang = _oblique_angle_for_face(ob.axis, fn)
                if 5.0 <= ang <= 85.0 and near_d < best_a2_near:
                    best_a2_near = near_d
                    best_a2 = (fn, t_face, p_face, ang)
        if best_a2 is not None:
            fn, t_face, p_face, ang = best_a2
            ob.entry_face = fn
            ob.open_faces = {fn}
            ob.anchor = p_face.copy()
            ob.oblique_entry_face = fn
            ob.oblique_face_pt = p_face
            ob.oblique_angle_deg = ang
            ob.oblique_depth = _compute_oblique_depth(ob, t_face, p_face, None, ext_groups, cone_segs)
            continue

        # 유형 B: 캐비티/깊은 포트 내부 경사드릴
        best_b = None
        best_b_key = (9, 999.0)
        for eg in ext_groups:
            if eg.is_mounting:
                continue
            hit, jpt = _groups_intersect_3d(ob, eg)
            if not hit or jpt is None:
                continue
            hit_f = _ray_face_intersection(p_ref, ob.axis, eg.entry_face, dims)
            if hit_f is None:
                continue
            t_face, p_face = hit_f
            if not ((t_face <= t_cyl_lo + 1.5) or (t_face >= t_cyl_hi - 1.5)):
                # 교차점이 외면 진입 측에 위치하는지 확인 (내부 중간 교차는 타겟 포트일 수 있음)
                continue
            d_2d = float(np.linalg.norm(p_face - eg.anchor))
            max_r = max((s.r for s in eg.segs), default=0.0)
            if d_2d > max_r + 2.5:
                continue
            # p_face가 비교차 먼 끝점보다 eg 교차점에 가까워야 진입 부모
            p_lo = p_ref + t_cyl_lo * ob.axis
            p_hi = p_ref + t_cyl_hi * ob.axis
            p_far_end = p_lo if np.linalg.norm(p_lo - p_face) >= np.linalg.norm(p_hi - p_face) else p_hi
            if float(np.linalg.norm(jpt - p_face)) > float(np.linalg.norm(p_far_end - p_face)) + 0.1:
                continue
            prio = 0 if eg.is_cavity else 1
            key = (prio, round(d_2d, 2))
            if key < best_b_key:
                best_b_key = key
                best_b = (eg, t_face, p_face, d_2d)
        if best_b is not None:
            eg, t_face, p_face, d_2d = best_b
            ob.parent_group = eg
            ob.oblique_entry_face = eg.entry_face
            ob.oblique_face_pt = p_face
            ob.oblique_angle_deg = _oblique_angle_for_face(ob.axis, eg.entry_face)
            ob.oblique_depth = _compute_oblique_depth(ob, t_face, p_face, eg, ext_groups, cone_segs)
            ob.oblique_eccentric = (d_2d > 1.5)
            eg.linked_obliques.append(ob)


def _cavity_split_vs_opposite_port(
    g: FeatureGroup,
    dims: Tuple[float, float, float],
    cone_segs: List[ConeSeg],
) -> Optional[Tuple[float, float, float, float, str]]:
    """양면 관통 일반 캐비티(예: CAV-3C)의 반대면에 표준 PF/M7 PLUG 포트가 동축으로 있는 경우 분리.
    반환: (cav_core_d, cav_depth, opp_core_d, opp_depth, opp_std_label) 또는 None
    """
    if not (g.is_cavity and not g.is_1sh10 and g.thru and g.entry_face != "INTERNAL" and g.segs):
        return None
    opp_fn = OPPOSITE_FACE.get(g.entry_face)
    if not opp_fn:
        return None
    opp_std = _detect_entry_std_port_on_face(g, opp_fn, dims, max_depth=22.0)
    if opp_std is None:
        return None

    # 반대면(opp_fn) 진입면 기준 깊이 순 정렬 → 직경이 다시 커지기 직전까지를 opp_segs로 분리
    segs_opp = []
    for s in g.segs:
        od0 = _depth_from_face_3d(s.p0, opp_fn, dims)
        od1 = _depth_from_face_3d(s.p1, opp_fn, dims)
        segs_opp.append((min(od0, od1), max(od0, od1), s.dia, s))
    segs_opp.sort(key=lambda x: (x[0], -x[2]))

    opp_segs = []
    cav_segs = []
    in_cav = False
    prev_od = segs_opp[0][2]
    for od0, od1, dia, s in segs_opp:
        if not in_cav:
            if opp_segs and dia > prev_od + 0.35:
                in_cav = True
            else:
                opp_segs.append((od0, od1, dia, s))
                prev_od = dia
        if in_cav:
            d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
            d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
            cav_segs.append((min(d0, d1), max(d0, d1), dia, s))

    # 단조 감소 분리 실패 시 기존 폴백 로직 수행
    if not cav_segs or not opp_segs:
        segs_ent = []
        for s in g.segs:
            d0 = _depth_from_face_3d(s.p0, g.entry_face, dims)
            d1 = _depth_from_face_3d(s.p1, g.entry_face, dims)
            segs_ent.append((min(d0, d1), max(d0, d1), s.dia, s))
        segs_ent.sort(key=lambda x: (x[0], -x[2]))

        opp_d_segs = []
        for _, _, dia, s in segs_ent:
            od0 = _depth_from_face_3d(s.p0, opp_fn, dims)
            od1 = _depth_from_face_3d(s.p1, opp_fn, dims)
            if min(od0, od1) <= 22.0:
                opp_d_segs.append((min(od0, od1), max(od0, od1), dia, s))
        if not opp_d_segs:
            return None
        opp_d_segs.sort(key=lambda x: (x[0], -x[2]))
        d_opp_tap = min(x[2] for x in opp_d_segs)

        cav_segs = []
        opp_segs = []
        in_opp = False
        cav_min_d = 1e9
        for d0, d1, dia, s in segs_ent:
            od0 = _depth_from_face_3d(s.p0, opp_fn, dims)
            od1 = _depth_from_face_3d(s.p1, opp_fn, dims)
            if not in_opp:
                if min(od0, od1) <= 22.0 and cav_segs and (dia <= cav_min_d * 0.65 or dia < d_opp_tap * 0.98):
                    in_opp = True
                elif cav_segs and dia <= cav_min_d * 0.65 and dia <= d_opp_tap + 0.5:
                    in_opp = True
            if in_opp:
                opp_segs.append((od0, od1, dia, s))
            else:
                cav_segs.append((d0, d1, dia, s))
                cav_min_d = min(cav_min_d, dia)

    if not cav_segs or not opp_segs:
        return None

    cav_core_d = min(x[2] for x in cav_segs)
    cav_depth_cyl = max(x[1] for x in cav_segs)
    opp_core_d = min(x[2] for x in opp_segs)
    opp_depth_cyl = max(max(x[0], x[1]) for x in opp_segs)

    # 동축 원뿔(118° 드릴 날끝 / 소경 테이퍼) 끝점 보정
    cav_depth = cav_depth_cyl
    opp_depth = opp_depth_cyl
    for cn in cone_segs:
        if abs(float(np.dot(cn.axis, g.axis))) < 0.995:
            continue
        wv = cn.p0 - g.anchor
        if float(np.linalg.norm(wv - np.dot(wv, g.axis) * g.axis)) > 0.45:
            continue
        if 45.0 <= cn.semi_deg <= 70.0:
            dc0 = _depth_from_face_3d(cn.p0, g.entry_face, dims)
            dc1 = _depth_from_face_3d(cn.p1, g.entry_face, dims)
            lo_c, hi_c = min(dc0, dc1), max(dc0, dc1)
            if abs(lo_c - cav_depth_cyl) <= 0.5 and (hi_c - cav_depth_cyl) <= 0.45 * cav_core_d + 0.8:
                cav_depth = max(cav_depth, hi_c)
            oc0 = _depth_from_face_3d(cn.p0, opp_fn, dims)
            oc1 = _depth_from_face_3d(cn.p1, opp_fn, dims)
            lo_o, hi_o = min(oc0, oc1), max(oc0, oc1)
            if abs(lo_o - opp_depth_cyl) <= 0.5 and (hi_o - opp_depth_cyl) <= 0.45 * opp_core_d + 0.8:
                opp_depth = max(opp_depth, hi_o)

    return (cav_core_d, cav_depth, opp_core_d, opp_depth, opp_std[1])


def bind_prt_cavities_to_groups(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    prt_meta: Dict,
    cone_segs: Optional[List[ConeSeg]] = None,
) -> None:
    """3D .prt 가공홀 파일명 멀티셋과 직경 시그니처로 FeatureGroup에 cavity_file / 취부홀 / 1SH10 / 경사가공 / work_spec 바인딩."""
    external = [g for g in groups if g.entry_face != "INTERNAL"]
    hole_files: List[str] = list(prt_meta.get("hole_files", []))
    cone_segs = cone_segs or []

    # 0) 관통 취부홀(HOLE) 선판별 — PT14/PT38 단일직경 오매칭 원천 차단!
    for g in external:
        if g.thru and not g.bottom_oring:
            dias_u = sorted(set(round(s.dia, 2) for s in g.segs), reverse=True)
            if len(dias_u) == 2:
                cb_seg = max(g.segs, key=lambda s: s.dia)
                in_seg = min(g.segs, key=lambda s: s.dia)
                if 5.2 <= in_seg.dia <= 22.0 and (in_seg.dia + 3.5) <= cb_seg.dia <= (in_seg.dia + 12.0) and 2.0 <= cb_seg.length <= 25.0:
                    g.is_mounting = True
                    g.mount_kind = "HOLE"
            elif len(dias_u) == 1 and 5.2 <= dias_u[0] <= 14.5:
                g.is_mounting = True
                g.mount_kind = "HOLE"

    assigned_groups = set()
    used_prt_idx = set()

    # 0-0) 1SH10 (A16927) 최우선 확정 + 실제 진입면 방향 교정 (41062 F2~F9 FRONT->BACK 교정 등)
    W_b, H_b, D_b = dims
    for gi, g in enumerate(external):
        if g.is_mounting:
            continue
        sh_det = _detect_1sh10_cavity(g, dims)
        if sh_det is not None:
            real_face, sh_start = sh_det
            g.is_1sh10 = True
            g.is_cavity = True
            g.cavity_file = "1SH10"
            g.sh10_start_depth = sh_start
            if g.entry_face != real_face:
                g.entry_face = real_face
                if real_face == "TOP":      g.anchor[1] = 0.0
                elif real_face == "BOTTOM": g.anchor[1] = H_b
                elif real_face == "LEFT":   g.anchor[0] = 0.0
                elif real_face == "RIGHT":  g.anchor[0] = W_b
                elif real_face == "FRONT":  g.anchor[2] = 0.0
                elif real_face == "BACK":   g.anchor[2] = D_b
            assigned_groups.add(gi)
            for pi, pname in enumerate(hole_files):
                if pi in used_prt_idx:
                    continue
                if "1SH10" in pname.upper():
                    used_prt_idx.add(pi)
                    break

    # 0-1) 진입면 순서 기반 표준 PF / M7 PLUG 1차 확정 (절대 캐비티/1SH10 덮어쓰지 않음!)
    for gi, g in enumerate(external):
        if g.is_mounting or gi in assigned_groups:
            continue
        std_det = _detect_entry_std_port(g, dims)
        if std_det is not None:
            det_key, det_lbl = std_det
            g.cavity_file = det_lbl
            g.is_cavity = False
            assigned_groups.add(gi)
            for pi, pname in enumerate(hole_files):
                if pi in used_prt_idx:
                    continue
                if _normalize_cav_key(pname) == det_key:
                    used_prt_idx.add(pi)
                    break

    # 1) .prt 가공홀 파일명 수량 제약 매칭 (최고점 우선 greedy, 관통 취부홀/확정 PF/1SH10 제외)
    if hole_files:
        sig_by_key = {k: (lbl, rngs, is_cav) for k, lbl, rngs, is_cav in CAVITY_DB}
        pairs: List[Tuple[float, int, int]] = []
        for gi, g in enumerate(external):
            if g.is_mounting or gi in assigned_groups:
                continue
            dias = sorted(set(round(s.dia, 2) for s in g.segs), reverse=True)
            tot_lg, _ = _group_total_len_and_core(g)
            has_oring = _detect_face_oring(g, dims) is not None
            for pi, pname in enumerate(hole_files):
                if pi in used_prt_idx:
                    continue
                norm_k = _normalize_cav_key(pname)
                sun_ent = SUN_WINNER_DB.get(norm_k)
                ent = sig_by_key.get(norm_k)
                if ent is None:
                    for sk, sv in sig_by_key.items():
                        if sk in norm_k or norm_k in sk:
                            norm_k = sk
                            ent = sv
                            sun_ent = SUN_WINNER_DB.get(sk)
                            break
                if ent is None:
                    continue
                if norm_k == "10W-2" and (tot_lg < 15.0 or has_oring):
                    continue
                _, rngs, is_cav = ent
                if (not is_cav) and len(dias) > 5:
                    continue
                forbid = (
                    [(float(r[0]), float(r[1])) for r in sun_ent.get("forbid_ranges", [])]
                    if sun_ent else LIMSCO_FORBID_BY_KEY.get(norm_k)
                )
                sc = _match_sig_score(dias, rngs, forbid_ranges=forbid)
                if sc > 0:
                    if sun_ent and not _check_sun_body_len(g, dims, sun_ent):
                        continue
                    if is_cav:
                        sc += 40.0
                    pairs.append((sc, gi, pi))
        pairs.sort(key=lambda x: -x[0])
        for sc, gi, pi in pairs:
            if gi in assigned_groups or pi in used_prt_idx:
                continue
            g = external[gi]
            pname = hole_files[pi]
            disp, is_cav = _format_std_port_or_cavity(pname)
            if is_cav:
                nk = _normalize_cav_key(pname)
                g.cavity_file = str(SUN_WINNER_DB[nk]["sun_code"]) if nk in SUN_WINNER_DB else pname.strip()
            else:
                g.cavity_file = disp
            g.is_cavity = is_cav
            assigned_groups.add(gi)
            used_prt_idx.add(pi)

        # 미매칭 다단 캐비티(.prt)와 미매칭 진짜 다단 홀(고유 직경 >= 5)만 1:1 보조 매칭
        rem_cav_prt = [
            (pi, hole_files[pi]) for pi in range(len(hole_files))
            if pi not in used_prt_idx and _format_std_port_or_cavity(hole_files[pi])[1]
        ]
        rem_multi_g = [
            gi for gi in range(len(external))
            if gi not in assigned_groups and not external[gi].is_mounting
            and len(set(round(s.dia, 1) for s in external[gi].segs)) >= 5
        ]
        rem_multi_g.sort(key=lambda gi: -max(s.dia for s in external[gi].segs))
        for (pi, pname), gi in zip(rem_cav_prt, rem_multi_g):
            g = external[gi]
            nk = _normalize_cav_key(pname)
            g.cavity_file = str(SUN_WINNER_DB[nk]["sun_code"]) if nk in SUN_WINNER_DB else pname.strip()
            g.is_cavity = True
            assigned_groups.add(gi)
            used_prt_idx.add(pi)

    # 2) 미매칭 그룹 표준 CAVITY_DB 자동 판별 (STEP 단독 입력 또는 .prt 누락분 보완)
    for gi, g in enumerate(external):
        if gi in assigned_groups or g.is_mounting:
            continue
        dias = sorted(set(round(s.dia, 2) for s in g.segs), reverse=True)
        tot_lg, _ = _group_total_len_and_core(g)
        has_oring = _detect_face_oring(g, dims) is not None
        best_sc = -1.0
        best_info = None
        for sk, lbl, rngs, is_cav in CAVITY_DB:
            if len(rngs) == 1:
                continue
            if sk == "10W-2" and (tot_lg < 15.0 or has_oring):
                continue
            if (not is_cav) and len(dias) > 5:
                continue
            sun_ent = SUN_WINNER_DB.get(sk)
            forbid = (
                [(float(r[0]), float(r[1])) for r in sun_ent.get("forbid_ranges", [])]
                if sun_ent else LIMSCO_FORBID_BY_KEY.get(sk)
            )
            sc = _match_sig_score(dias, rngs, forbid_ranges=forbid)
            if sc > 0 and sun_ent and not _check_sun_body_len(g, dims, sun_ent):
                continue
            if is_cav and sc > 0:
                sc += 40.0
            if sc > best_sc:
                best_sc = sc
                best_info = (lbl, is_cav)
        if best_info is not None and best_sc > 0:
            g.cavity_file = best_info[0]
            g.is_cavity = best_info[1]

    # 2-4) PT 테이퍼 포트(PT1/8~PT1-1/2, semi_deg 1.4°~8.0°) 미매칭 진입면 자동 확정
    for g in external:
        if g.is_mounting or g.is_cavity or g.cavity_file:
            continue
        pt_lbl = _detect_entry_pt_port_on_face(g, g.entry_face, dims, cone_segs)
        if pt_lbl:
            g.cavity_file = pt_lbl
            g.is_cavity = False

    # 2-5) 경사가공 3유형(A-1 얕은 오링홈, A-2 단독 외면, B 캐비티 내부) 통합 해석
    _resolve_oblique_drills(groups, dims, cone_segs)

    # 3) 블라인드 볼트 탭 취부홀(TAP) 판별 — 미매칭 단일/챔퍼 홀 & 표준 미터 탭 드릴 직경
    tap_table = [
        (4, 3.2, 3.4), (5, 4.1, 4.3), (6, 4.9, 5.2), (8, 6.7, 7.0),
        (10, 8.4, 8.7), (12, 10.1, 10.5), (14, 11.9, 12.3), (16, 13.9, 14.3),
    ]

    def _fmt_d(v: float) -> str:
        return f"{v:.0f}" if abs(v - round(v)) < 0.08 else f"{v:.1f}"

    def _fmt_l(v: float) -> str:
        return f"{round(v):.0f}"

    def _format_oblique_item(ob_grp: FeatureGroup) -> str:
        ob_dia = max((s.dia for s in ob_grp.segs), default=0.0)
        if ob_grp.oblique_entry_face and ob_grp.oblique_depth > 0.1:
            ob_len = ob_grp.oblique_depth
            ang_v = ob_grp.oblique_angle_deg
        else:
            ts_o = [float(np.dot(pt - ob_grp.anchor, ob_grp.axis)) for s in ob_grp.segs for pt in (s.p0, s.p1)]
            ob_len = max(ts_o) - min(ts_o) if ts_o else 0.0
            ang_v = math.degrees(math.acos(min(1.0, abs(float(ob_grp.axis[1])))))
        ecc_s = ",편심" if ob_grp.oblique_eccentric else ""
        return f"Ø{_fmt_d(ob_dia)}X{_fmt_l(ob_len)}L({round(ang_v):.0f}°{ecc_s})"

    def _format_linked_obliques_prefix(ob_list: List[FeatureGroup]) -> str:
        if not ob_list:
            return ""
        cnt_map: Dict[str, int] = defaultdict(int)
        order_k: List[str] = []
        for ob_grp in ob_list:
            k = _format_oblique_item(ob_grp)
            if k not in cnt_map:
                order_k.append(k)
            cnt_map[k] += 1
        parts = [f"{cnt_map[k]}-{k}" if cnt_map[k] > 1 else k for k in order_k]
        return ",".join(parts) + ",\n         "

    # A-2로 승격된 단독 외면 경사포트 포함하여 외부 그룹 전체 작업지시서 생성
    prt_hole_bboxes_uvw = _build_prt_hole_bboxes_uvw(groups, dims, prt_meta)
    prt_meta["prt_hole_bboxes_uvw"] = prt_hole_bboxes_uvw

    all_ext = [g for g in groups if g.entry_face != "INTERNAL"]
    for g in all_ext:
        # 유형 A-2: 외곽면 직접 진입 단독 경사포트
        if any(s.is_oblique for s in g.segs):
            g.work_spec = _format_oblique_item(g)
            continue

        _, core_d = _group_total_len_and_core(g)
        tot_l = _smart_drill_depth(g, dims, cone_segs)
        dias = sorted(set(round(s.dia, 2) for s in g.segs), reverse=True)

        if not g.is_mounting and not g.cavity_file and not g.thru and not g.bottom_oring and not g.linked_obliques and len(dias) == 1 and tot_l <= 35.0:
            for m_sz, lo, hi in tap_table:
                if lo <= core_d <= hi:
                    prt_res_t = _resolve_prt_hole_depth_for_face(g, g.entry_face, core_d, tot_l, dims, prt_hole_bboxes_uvw)
                    tap_l = prt_res_t[1] if (prt_res_t is not None and not prt_res_t[0]) else tot_l
                    g.is_mounting = True
                    g.mount_kind = "TAP"
                    g.work_spec = f"M{m_sz}X{_fmt_l(tap_l)}L"
                    break
            if g.is_mounting:
                continue

        # 1SH10 (A16927) 전용 표기: Ø{core}X{THRU/L},A16927,PF1/4 (절대 LS+0.5L 금지!)
        if g.is_1sh10:
            len_str = "THRU" if g.thru else f"{_fmt_l(tot_l)}L"
            g.work_spec = f"Ø{_fmt_d(core_d)}X{len_str},A16927,PF1/4"
            continue

        # 유형 A-1: 얕은 면 오링홈 + 경사드릴 진입
        face_or_a1 = _detect_face_oring(g, dims) if g.linked_obliques else None
        if g.linked_obliques and not g.is_cavity and (face_or_a1 is not None or (not g.thru and tot_l <= 4.5)):
            ob_s = _format_oblique_item(g.linked_obliques[0])
            if face_or_a1 is not None:
                p_nm, d_out, dep_or = face_or_a1
                dep_s = f"{dep_or:.1f}".rstrip("0").rstrip(".")
                g.work_spec = f"{ob_s},{p_nm}(Ø{_fmt_d(d_out)}X{dep_s}L)"
            else:
                g.work_spec = ob_s
            continue

        # 일반 캐비티 반대면에 표준 PF/M7 PLUG 포트가 동축 관통된 경우 (예: CAV-3C + GA/GB PF1/4)
        split_cav = _cavity_split_vs_opposite_port(g, dims, cone_segs)
        if split_cav is not None:
            cav_core_d, cav_depth, _, _, _ = split_cav
            core_d = cav_core_d
            base_depth = cav_depth
            len_str = f"{_fmt_l(cav_depth)}L"
        else:
            base_depth = tot_l
            len_str = "THRU" if g.thru else f"{_fmt_l(tot_l)}L"
        # PRT 피처 원본(미절단) 깊이 우선 적용 (단, 취부 관통홀 HOLE 및 1SH10 제외)
        if not (g.is_mounting and g.mount_kind == "HOLE"):
            prt_res = _resolve_prt_hole_depth_for_face(g, g.entry_face, core_d, base_depth, dims, prt_hole_bboxes_uvw)
            if prt_res is not None:
                prt_thru, prt_depth = prt_res
                len_str = "THRU" if prt_thru else f"{_fmt_l(prt_depth)}L"
        if g.cavity_file:
            sun_ent = SUN_WINNER_DB.get(_normalize_cav_key(g.cavity_file))
            if g.is_cavity and sun_ent is not None:
                disp_cav = str(sun_ent["sun_code"])
                g.cavity_file = disp_cav
                ok_ls, d_ls = _measure_sun_ls(g, dims, sun_ent)
                if not ok_ls:
                    d_ls = float(sun_ent.get("default_ls_depth", 0.0))
                ls_tag = "(LS)" if d_ls < 0.35 else f"(LS+{_fmt_ls_val(d_ls)}L)"
                spec = f"Ø{_fmt_d(core_d)}X{len_str},{disp_cav}{ls_tag}"
                if g.linked_obliques:
                    spec = _format_linked_obliques_prefix(g.linked_obliques) + spec
            else:
                ls_depth, outer_cb = _measure_cavity_ls(g, dims)
                if g.is_cavity:
                    no_ls = _normalize_cav_key(g.cavity_file) in LIMSCO_NO_LS_KEYS
                    if outer_cb is not None:
                        d_cb, l_cb, ls2 = outer_cb
                        if no_ls:
                            spec = f"Ø{_fmt_d(core_d)}X{len_str},Ø{_fmt_d(d_cb)}X{_fmt_l(l_cb)}L(C.B),{g.cavity_file}"
                        else:
                            spec = f"Ø{_fmt_d(d_cb)}X{_fmt_l(l_cb)}L,{g.cavity_file}(LS+{_fmt_ls_val(ls2)}L)"
                    elif (not no_ls) and ls_depth is not None:
                        spec = f"Ø{_fmt_d(core_d)}X{len_str},{g.cavity_file}(LS+{_fmt_ls_val(ls_depth)}L)"
                    else:
                        spec = f"Ø{_fmt_d(core_d)}X{len_str},{g.cavity_file}"
                    if g.linked_obliques:
                        spec = _format_linked_obliques_prefix(g.linked_obliques) + spec
                else:
                    if "M7 PLUG" in g.cavity_file and ls_depth is not None and ls_depth >= 1.5:
                        spec = f"Ø{_fmt_d(core_d)}X{len_str},{g.cavity_file}(CB)"
                    elif g.cavity_file in ("PF1/8", "PF1/4", "PF3/8") and ls_depth is not None and ls_depth >= 2.0:
                        spec = f"Ø{_fmt_d(core_d)}X{len_str},{g.cavity_file}(CBX{_fmt_ls_val(ls_depth)}L)"
                    else:
                        spec = f"Ø{_fmt_d(core_d)}X{len_str},{g.cavity_file}"
                    if g.linked_obliques:
                        spec = _format_linked_obliques_prefix(g.linked_obliques) + spec
        elif len(dias) == 2 and g.thru:
            cb_seg = max(g.segs, key=lambda s: s.dia)
            in_seg = min(g.segs, key=lambda s: s.dia)
            if cb_seg.length <= 3.5:
                cb_s = f"{cb_seg.length:.1f}".rstrip("0").rstrip(".")
                spec = f"Ø{_fmt_d(in_seg.dia)}XTHRU,Ø{_fmt_d(cb_seg.dia)}X{cb_s}L"
            else:
                spec = f"Ø{_fmt_d(in_seg.dia)}XTHRU,Ø{_fmt_d(cb_seg.dia)}X{_fmt_l(cb_seg.length)}L(CB)"
        elif g.thru and len(dias) == 1:
            if 6.8 <= core_d <= 7.2:
                spec = f"Ø{_fmt_d(core_d)}XTHRU(M6 BOLT)"
            elif 8.8 <= core_d <= 9.2:
                spec = f"Ø{_fmt_d(core_d)}XTHRU(M8 BOLT)"
            else:
                spec = f"Ø{_fmt_d(core_d)}XTHRU"
        elif g.bottom_oring:
            spec = f"Ø{_fmt_d(core_d)}X{len_str},P12 O-RING"
        elif not g.thru and len(dias) >= 2:
            face_or = _detect_face_oring(g, dims)
            if face_or is not None:
                p_nm, d_out, dep_or = face_or
                dep_s = f"{dep_or:.1f}".rstrip("0").rstrip(".")
                spec = f"Ø{_fmt_d(core_d)}X{len_str},{p_nm}(Ø{_fmt_d(d_out)}X{dep_s}L)"
            else:
                # 비관통 2단 홀(예: BACK A1: Ø32×2.7L 스팟페이스 + Ø18×31L)
                ls_depth, _ = _measure_cavity_ls(g, dims)
                cb_seg = max(g.segs, key=lambda s: s.dia)
                in_seg = min(g.segs, key=lambda s: s.dia)
                if ls_depth is not None and cb_seg.dia > in_seg.dia + 2.0:
                    ls_s = f"{ls_depth:.1f}".rstrip("0").rstrip(".")
                    spec = f"Ø{_fmt_d(in_seg.dia)}X{len_str},Ø{_fmt_d(cb_seg.dia)}X{ls_s}L"
                else:
                    spec = f"Ø{_fmt_d(core_d)}X{len_str}"
        else:
            spec = f"Ø{_fmt_d(core_d)}X{len_str}"
        g.work_spec = spec


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        return _levenshtein(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        cur = [i + 1]
        for j, cb in enumerate(b):
            cur.append(min(prev[j + 1] + 1, cur[j] + 1, prev[j] + (ca != cb)))
        prev = cur
    return prev[-1]


def _build_glyph_templates() -> Tuple[List[str], np.ndarray]:
    """32×32 정규화 채움(Solid) + 블러 문자 비트맵 템플릿(A-Z, 0-9, -) 생성.
    Creo font3d 이중 외곽선 루프를 Even-Odd 채움한 결과와 1:1 매칭.
    """
    chars = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")
    font_p = WIN_ARIAL if Path(WIN_ARIAL).exists() else WIN_MALGUN
    try:
        fnt = ImageFont.truetype(font_p, 48)
    except Exception:
        fnt = ImageFont.load_default()
    tmps = []
    for ch in chars:
        im = Image.new("L", (72, 72), 0)
        dr = ImageDraw.Draw(im)
        dr.text((36, 36), ch, font=fnt, fill=255, anchor="mm")
        arr = np.asarray(im, dtype=np.float32)
        ys, xs = np.where(arr > 40.0)
        if len(xs) == 0:
            crop = np.zeros((32, 32), dtype=np.float32)
        else:
            sub = im.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
            sw, sh = sub.size
            sc = 26.0 / max(sw, sh)
            nw, nh = max(1, int(round(sw * sc))), max(1, int(round(sh * sc)))
            sub_r = sub.resize((nw, nh), Image.BILINEAR)
            canvas = Image.new("L", (32, 32), 0)
            canvas.paste(sub_r, ((32 - nw) // 2, (32 - nh) // 2))
            canvas = canvas.filter(ImageFilter.GaussianBlur(radius=1.0))
            crop = np.asarray(canvas, dtype=np.float32) / 255.0
        nrm = float(np.linalg.norm(crop))
        tmps.append((crop / nrm if nrm > 1e-6 else crop).ravel())
    return chars, np.vstack(tmps)


def _rasterize_filled_loops(
    rot_segs: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    x0: float, y0: float, sc: float, iw: int, ih: int,
) -> Image.Image:
    """각인 이중 외곽선 선분에서 폐곡선 루프를 추출해 Even-Odd XOR 채움으로 깨끗한 Solid 글리프 생성."""
    def qpt(p: Tuple[float, float]) -> Tuple[int, int]:
        return (round(p[0] * 50.0), round(p[1] * 50.0))

    adj: Dict[Tuple[int, int], List[Tuple[int, int]]] = defaultdict(list)
    pt_coord: Dict[Tuple[int, int], Tuple[float, float]] = {}
    for a, b in rot_segs:
        qa, qb = qpt(a), qpt(b)
        if qa == qb:
            continue
        pt_coord[qa] = a
        pt_coord[qb] = b
        adj[qa].append(qb)
        adj[qb].append(qa)

    visited_edges = set()
    loops: List[Tuple[float, List[Tuple[float, float]]]] = []
    for u in list(adj.keys()):
        for v in adj[u]:
            ek = (min(u, v), max(u, v))
            if ek in visited_edges:
                continue
            path = [u, v]
            visited_edges.add(ek)
            cur = v
            for _ in range(500):
                nxt_cands = [w for w in adj[cur] if (min(cur, w), max(cur, w)) not in visited_edges]
                if not nxt_cands:
                    break
                nxt = nxt_cands[0]
                visited_edges.add((min(cur, nxt), max(cur, nxt)))
                path.append(nxt)
                cur = nxt
                if cur == u:
                    break
            if len(path) >= 3 and path[-1] == path[0]:
                pts_px = [
                    ((pt_coord[p][0] - x0) * sc + 8.0, ih - ((pt_coord[p][1] - y0) * sc + 8.0))
                    for p in path[:-1]
                ]
                area = 0.0
                for i in range(len(pts_px)):
                    p1, p2 = pts_px[i], pts_px[(i + 1) % len(pts_px)]
                    area += p1[0] * p2[1] - p2[0] * p1[1]
                loops.append((abs(area) * 0.5, pts_px))

    if loops:
        arr = np.zeros((ih, iw), dtype=np.uint8)
        loops.sort(key=lambda t: -t[0])
        for _, pts_px in loops:
            tmp = Image.new("L", (iw, ih), 0)
            ImageDraw.Draw(tmp).polygon(pts_px, fill=1)
            arr ^= np.asarray(tmp, dtype=np.uint8)
        return Image.fromarray(arr * 255, mode="L")

    im = Image.new("L", (iw, ih), 0)
    dr = ImageDraw.Draw(im)
    for a, b in rot_segs:
        pa = ((a[0] - x0) * sc + 8.0, ih - ((a[1] - y0) * sc + 8.0))
        pb = ((b[0] - x0) * sc + 8.0, ih - ((b[1] - y0) * sc + 8.0))
        dr.line((pa, pb), fill=255, width=2)
    return im


def _split_wide_span_recursive(
    col_sum: np.ndarray, sx0: int, sx1: int, h_px: float, depth: int = 0
) -> List[Tuple[int, int]]:
    """글자 높이 * 1.15 초과 붙은 구간을 재귀적으로 최소 투영 열에서 분할 (GBK1, GBK2 등 다문자 완벽 분할)."""
    if depth >= 4 or (sx1 - sx0) <= h_px * 1.15:
        return [(sx0, sx1)]
    mid_lo = sx0 + int((sx1 - sx0) * 0.35)
    mid_hi = sx0 + int((sx1 - sx0) * 0.65)
    if mid_hi <= mid_lo + 1:
        return [(sx0, sx1)]
    split_x = mid_lo + int(np.argmin(col_sum[mid_lo:mid_hi]))
    return (
        _split_wide_span_recursive(col_sum, sx0, split_x, h_px, depth + 1)
        + _split_wide_span_recursive(col_sum, split_x, sx1, h_px, depth + 1)
    )


def _ocr_engraving_cluster(
    segs_2d: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    glyph_chars: List[str],
    glyph_mat: np.ndarray,
    font3d_pool: List[str],
) -> str:
    """각인 벡터 선분 군집을 4방향 회전 점검 후 Even-Odd 폐곡선 채움 + 블러 Solid 템플릿 매칭 OCR."""
    if not segs_2d:
        return ""
    pts = np.array([p for s in segs_2d for p in s], dtype=np.float64)
    cx0, cy0 = pts.mean(axis=0)
    char_idx = {ch: i for i, ch in enumerate(glyph_chars)}
    best_txt = ""
    best_score = -1.0
    best_raw_avg = -1.0

    def _eval_orient(deg: int, flip_y: bool) -> Tuple[str, float, float]:
        rad = math.radians(deg)
        cs, sn = math.cos(rad), math.sin(rad)
        rot_segs = []
        for a, b in segs_2d:
            ax, ay = a[0] - cx0, (-1.0 if flip_y else 1.0) * (a[1] - cy0)
            bx, by = b[0] - cx0, (-1.0 if flip_y else 1.0) * (b[1] - cy0)
            rot_segs.append(((ax * cs - ay * sn, ax * sn + ay * cs), (bx * cs - by * sn, bx * sn + by * cs)))
        rpts = np.array([p for s in rot_segs for p in s])
        x0, y0 = rpts.min(axis=0)
        x1, y1 = rpts.max(axis=0)
        rw, rh = x1 - x0, y1 - y0
        if rh < 1.0 or rw < 0.5:
            return "", -1.0, -1.0
        # 2글자 이상 뚜렷한 가로 장방형 각인은 세로 방향 배제
        if (max(rw, rh) / max(1e-6, min(rw, rh))) > 1.45 and rw < rh:
            return "", -1.0, -1.0
        if rw < rh * 0.42:
            return "", -1.0, -1.0
        h_target = 48.0
        sc = h_target / rh
        iw = max(10, int(math.ceil(rw * sc)) + 16)
        ih = 64
        im = _rasterize_filled_loops(rot_segs, x0, y0, sc, iw, ih)
        arr = np.asarray(im, dtype=np.float32)
        col_sum = arr.sum(axis=0)
        in_ch = False
        raw_spans: List[Tuple[int, int]] = []
        sx = 0
        for xi in range(iw):
            if col_sum[xi] > 10.0 and not in_ch:
                in_ch = True
                sx = xi
            elif col_sum[xi] <= 10.0 and in_ch:
                in_ch = False
                if xi - sx >= 3:
                    raw_spans.append((sx, xi))
        if in_ch and iw - sx >= 3:
            raw_spans.append((sx, iw))
        spans: List[Tuple[int, int]] = []
        for sx0, sx1 in raw_spans:
            spans.extend(_split_wide_span_recursive(col_sum, sx0, sx1, h_target))
        if not spans or len(spans) > 10:
            return "", -1.0, -1.0
        char_scores_list: List[np.ndarray] = []
        chars_out = []
        sc_sum = 0.0
        for sx0, sx1 in spans:
            ys, xs = np.where(arr[:, sx0:sx1] > 40.0)
            if len(xs) == 0:
                continue
            sub = im.crop((sx0 + int(xs.min()), int(ys.min()), sx0 + int(xs.max()) + 1, int(ys.max()) + 1))
            sw, sh = sub.size
            s_fit = 26.0 / max(sw, sh)
            nw, nh = max(1, int(round(sw * s_fit))), max(1, int(round(sh * s_fit)))
            sub_r = sub.resize((nw, nh), Image.BILINEAR)
            cv = Image.new("L", (32, 32), 0)
            cv.paste(sub_r, ((32 - nw) // 2, (32 - nh) // 2))
            cv = cv.filter(ImageFilter.GaussianBlur(radius=1.0))
            vec = (np.asarray(cv, dtype=np.float32) / 255.0).ravel()
            nrm = float(np.linalg.norm(vec))
            if nrm < 1e-6:
                continue
            scores = glyph_mat @ (vec / nrm)
            char_scores_list.append(scores)
            idx_b = int(np.argmax(scores))
            chars_out.append(glyph_chars[idx_b])
            sc_sum += float(scores[idx_b])
        if not chars_out:
            return "", -1.0, -1.0

        greedy_raw = sc_sum / len(chars_out)
        greedy_cand = "".join(chars_out)
        # Creo font3d 직선형 숫자 '1'은 'I'와 동일 형상 -> 끝자리 'I' 보정 (AI->A1, BI->B1, BKI->BK1 등)
        if len(greedy_cand) >= 2 and greedy_cand.endswith("I") and greedy_cand not in font3d_pool:
            greedy_cand = greedy_cand[:-1] + "1"

        len_bonus = 0.05 if len(char_scores_list) >= 2 else 0.0
        best_o_cand = ""
        best_o_adj = -1.0
        best_o_raw = -1.0

        if not flip_y:
            best_o_cand = greedy_cand
            best_o_raw = greedy_raw
            best_o_adj = greedy_raw + len_bonus + (0.08 if greedy_cand in font3d_pool else 0.0)
        elif greedy_cand in font3d_pool:
            best_o_cand = greedy_cand
            best_o_raw = greedy_raw
            best_o_adj = greedy_raw + len_bonus + 0.08

        # font3d_pool 내 같은 길이 후보 직접 문자점수 평가 (PL: P=0.965, L=0.752 + 0.08 > PE)
        if font3d_pool:
            n_ch = len(char_scores_list)
            for fc in font3d_pool:
                if len(fc) != n_ch:
                    continue
                if not all(ch in char_idx for ch in fc):
                    continue
                f_sum = 0.0
                for ci, ch in enumerate(fc):
                    sc_v = float(char_scores_list[ci][char_idx[ch]])
                    if ch == "1" and "I" in char_idx:
                        sc_v = max(sc_v, float(char_scores_list[ci][char_idx["I"]]))
                    elif ch == "3" and "S" in char_idx:
                        sc_v = max(sc_v, 0.92 * float(char_scores_list[ci][char_idx["S"]]))
                    f_sum += sc_v
                f_raw = f_sum / n_ch
                f_adj = f_raw + len_bonus + 0.08
                if f_adj > best_o_adj:
                    best_o_adj = f_adj
                    best_o_raw = f_raw
                    best_o_cand = fc

        return best_o_cand, best_o_adj, best_o_raw

    for deg in (0, 90, 180, 270):
        cand, adj_sc, raw_avg = _eval_orient(deg, False)
        if adj_sc > best_score:
            best_score, best_txt, best_raw_avg = adj_sc, cand, raw_avg

    # 정방향으로 충분한 신뢰도(>= 0.55)를 못 얻었을 때만 flip_y 폴백 평가
    if best_raw_avg < 0.55 and font3d_pool:
        for deg in (0, 180):
            cand, adj_sc, raw_avg = _eval_orient(deg, True)
            if adj_sc > best_score:
                best_score, best_txt, best_raw_avg = adj_sc, cand, raw_avg

    return best_txt


def bind_model_tree_names(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    prt_meta: Dict,
    face_port_names: Dict[Tuple[str, int], str],
    cone_segs: Optional[List[ConeSeg]] = None,
) -> int:
    """Creo .prt 모델트리 사용자 지정 피처명(밸브 모델코드 등)을 3D BBox + 스케치명으로 FeatureGroup에 1:1 매칭."""
    named: List[Dict] = list(prt_meta.get("named_features", []))
    with_bb = [nf for nf in named if nf.get("bbox_creo") is not None]
    if not with_bb:
        return 0
    W, H, D = dims
    ext = [g for g in groups if g.entry_face != "INTERNAL" and g.segs]
    if not ext:
        return 0

    # Creo 블록 좌표계 원점/부호 추정: (0..W, -H..0, -D..0) 등 8개 반전 조합 중 최고 매칭률 선택
    all_mn = np.min([nf["bbox_creo"][0] for nf in with_bb], axis=0)
    all_mx = np.max([nf["bbox_creo"][1] for nf in with_bb], axis=0)
    base_origins = []
    for ox in (0.0, all_mn[0], all_mx[0] - W):
        base_origins.append(ox)
    # 후보 기준점: Creo 기본 파트 원점(0, -H, -D) / (0, 0, 0) / 바운딩 기반
    c_origins = [
        (0.0, 0.0, 0.0),
        (0.0, -H, -D),
    ]
    c_oxs = [0.0, all_mn[0]]
    c_oys = [0.0, -H, all_mn[1]]
    c_ozs = [0.0, -D, all_mn[2]]

    def _score_mapping(nf_list, sx, sy, sz, ox, oy, oz):
        def _xform(pt):
            u = (W - (pt[0] - ox)) if sx < 0 else (pt[0] - ox)
            v = (H - (pt[1] - oy)) if sy < 0 else (pt[1] - oy)
            w = (D - (pt[2] - oz)) if sz < 0 else (pt[2] - oz)
            return np.array([u, v, w], dtype=np.float64)

        pairs = []
        for ni, nf in enumerate(nf_list):
            mn_u = _xform(nf["bbox_creo"][0])
            mx_u = _xform(nf["bbox_creo"][1])
            lo_u = np.minimum(mn_u, mx_u)
            hi_u = np.maximum(mn_u, mx_u)
            mid_u = 0.5 * (lo_u + hi_u)
            sk_norm = _normalize_cav_key(nf["sketch"]) if nf["sketch"] else ""
            for gi, g in enumerate(ext):
                max_r = max((s.r for s in g.segs), default=5.0)
                w_vec = mid_u - g.anchor
                d_ln = float(np.linalg.norm(w_vec - np.dot(w_vec, g.axis) * g.axis))
                if d_ln > max_r + 3.5:
                    continue
                # 축방향 구간 겹침 확인
                t_gs = [float(np.dot(pt - g.anchor, g.axis)) for s in g.segs for pt in (s.p0, s.p1)]
                t_g0, t_g1 = min(t_gs), max(t_gs)
                t_b0 = float(np.dot(lo_u - g.anchor, g.axis))
                t_b1 = float(np.dot(hi_u - g.anchor, g.axis))
                lo_b, hi_b = min(t_b0, t_b1), max(t_b0, t_b1)
                ov = min(t_g1, hi_b) - max(t_g0, lo_b)
                if ov < -5.0:
                    continue
                # 양면 관통홀의 경우 BBox가 반대면에만 닿으면 반대면으로 귀속!
                target_fn = g.entry_face
                if g.thru and len(g.open_faces) >= 2:
                    ent_d_min = min(_depth_from_face_3d(lo_u, g.entry_face, dims), _depth_from_face_3d(hi_u, g.entry_face, dims))
                    opp_fn = OPPOSITE_FACE.get(g.entry_face)
                    if opp_fn and opp_fn in g.open_faces:
                        opp_d_min = min(_depth_from_face_3d(lo_u, opp_fn, dims), _depth_from_face_3d(hi_u, opp_fn, dims))
                        if opp_d_min <= 1.5 and ent_d_min > 1.5:
                            target_fn = opp_fn
                sc = 100.0 - d_ln * 6.0 + min(ov, 30.0) * 0.5
                if sk_norm and g.cavity_file and _normalize_cav_key(g.cavity_file) == sk_norm:
                    sc += 50.0
                if nf["sketch"] and g.is_cavity:
                    sc += 15.0
                pairs.append((sc, ni, gi, target_fn))
        pairs.sort(key=lambda x: -x[0])
        used_n, used_g, matched = set(), set(), []
        tot_sc = 0.0
        for sc, ni, gi, target_fn in pairs:
            if ni in used_n or (target_fn, gi) in used_g:
                continue
            used_n.add(ni); used_g.add((target_fn, gi))
            matched.append((ni, gi, target_fn, sc))
            tot_sc += sc
        return len(matched), tot_sc, matched

    # Creo 기본 축매핑(u=W-x, v=H+y, w=D+z) 우선 확인 후, 부족하면 8부호 전체 탐색
    best_res = (0, -1e9, [])
    best_cfg = (-1, 1, 1, 0.0, -H, -D)
    pref_cfgs = [
        (-1, 1, 1, 0.0, -H, -D),
        (1, -1, -1, 0.0, 0.0, 0.0),
        (1, 1, 1, 0.0, 0.0, 0.0),
    ]
    tried = set()
    for cfg in pref_cfgs:
        tried.add(cfg)
        n_m, s_m, mp = _score_mapping(with_bb, *cfg)
        if (n_m, s_m) > (best_res[0], best_res[1]):
            best_res = (n_m, s_m, mp)
            best_cfg = cfg
    if best_res[0] < len(with_bb):
        for sx in (1, -1):
            for sy in (1, -1):
                for sz in (1, -1):
                    for ox in (0.0, all_mn[0]):
                        for oy in (0.0, -H, all_mn[1]):
                            for oz in (0.0, -D, all_mn[2]):
                                cfg = (sx, sy, sz, ox, oy, oz)
                                if cfg in tried:
                                    continue
                                tried.add(cfg)
                                n_m, s_m, mp = _score_mapping(with_bb, *cfg)
                                if (n_m, s_m) > (best_res[0], best_res[1]):
                                    best_res = (n_m, s_m, mp)
                                    best_cfg = cfg
                                if best_res[0] == len(with_bb) and s_m > len(with_bb) * 90.0:
                                    break

    if best_res[0] > 0:
        prt_meta["creo_xform"] = best_cfg

    cone_segs = cone_segs or []
    bound_cnt = 0
    for ni, gi, target_fn, _ in best_res[2]:
        nf = with_bb[ni]
        g = ext[gi]
        nm = nf["name"]
        if target_fn == g.entry_face:
            g.model_tree_name = nm
            # 세목 탭(예: M10×0.75 EYE-BOLT) 보강
            if nf.get("screw_size") and not g.is_cavity:
                tot_l = _smart_drill_depth(g, dims, cone_segs)
                g.is_mounting = True
                g.mount_kind = "TAP"
                g.work_spec = f"{nf['screw_size']}X{round(tot_l):.0f}L"
            if g.is_cavity or not g.is_engraved:
                g.port_name = nm
                face_port_names[(g.entry_face, id(g))] = nm
        else:
            if (target_fn, id(g)) not in face_port_names:
                face_port_names[(target_fn, id(g))] = nm
        bound_cnt += 1
    return bound_cnt


def bind_annotation_notes(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    prt_meta: Dict,
    face_port_names: Dict[Tuple[str, int], str],
    cone_segs: Optional[List[ConeSeg]] = None,
) -> set:
    """Creo 3D 주석(#Notes / Sld_Notes)을 3D 좌표 → 면 판정 → 1:1 최근접 홀 매칭.
    모델트리 이름(bind_model_tree_names) 이후에 호출되어, 둘 다 있으면 주석이 최우선 적용된다.
    반환: annotated_on_face (set of (face, id(group)))
    """
    notes: List[Dict] = list(prt_meta.get("annotation_notes", []))
    valid_notes = [
        nt for nt in notes
        if nt.get("point_creo") is not None
        and nt.get("text", "").strip()
        and len(nt["text"].strip()) <= 32
        and len(nt["text"].splitlines()) <= 2
    ]
    annotated_on_face: set = set()
    if not valid_notes:
        return annotated_on_face

    W, H, D = dims
    ext = [g for g in groups if g.entry_face != "INTERNAL" and g.segs]
    if not ext:
        return annotated_on_face

    def _xform_pt(pt: np.ndarray, cfg: Tuple[int, int, int, float, float, float]) -> np.ndarray:
        sx, sy, sz, ox, oy, oz = cfg
        u = (W - (pt[0] - ox)) if sx < 0 else (pt[0] - ox)
        v = (H - (pt[1] - oy)) if sy < 0 else (pt[1] - oy)
        w = (D - (pt[2] - oz)) if sz < 0 else (pt[2] - oz)
        return np.array([u, v, w], dtype=np.float64)

    def _detect_note_face(p_u: np.ndarray) -> Optional[str]:
        u, v, w = float(p_u[0]), float(p_u[1]), float(p_u[2])
        if not (-60.0 <= u <= W + 60.0 and -60.0 <= v <= H + 60.0 and -60.0 <= w <= D + 60.0):
            return None
        cands = [
            (abs(v), "TOP"),
            (abs(v - H), "BOTTOM"),
            (abs(u), "LEFT"),
            (abs(u - W), "RIGHT"),
            (abs(w), "FRONT"),
            (abs(w - D), "BACK"),
        ]
        cands.sort(key=lambda x: x[0])
        if cands[0][0] <= 1.2:
            return cands[0][1]
        return None

    def _eval_cfg(cfg: Tuple[int, int, int, float, float, float]):
        score = 0.0
        by_face: Dict[str, List[Tuple[int, str, Tuple[float, float]]]] = defaultdict(list)
        for ni, nt in enumerate(valid_notes):
            p_u = _xform_pt(nt["point_creo"], cfg)
            fn = _detect_note_face(p_u)
            if not fn:
                continue
            by_face[fn].append((ni, nt["text"].strip(), project_to_view(fn, p_u, dims)))

        matched_all: List[Tuple[str, int, str, FeatureGroup]] = []
        for fn, n_items in by_face.items():
            cand_groups = [g for g in ext if g.entry_face == fn or fn in g.open_faces]
            if not cand_groups:
                continue
            vw, vh = view_size(fn, dims)
            non_mnt_cnt = sum(1 for g in cand_groups if not g.is_mounting)
            pair_d = []
            for ni, txt, (nx, ny) in n_items:
                t_norm = _normalize_cav_key(txt)
                for g in cand_groups:
                    gx, gy = project_to_view(fn, g.anchor, dims)
                    max_r = max((s.r for s in g.segs), default=5.0)
                    dist = math.hypot(gx - nx, gy - ny)
                    lim = max(max_r + 65.0, 1.0 * max(vw, vh)) if non_mnt_cnt == 1 else (max_r + 45.0)
                    if dist > lim:
                        continue
                    rim_dist = max(0.0, dist - max_r)
                    is_bolt_penalty = 18.0 if (g.is_mounting or "BOLT" in g.work_spec) else 0.0
                    cav_match_bonus = 35.0 if (t_norm and g.cavity_file and _normalize_cav_key(g.cavity_file) == t_norm) else 0.0
                    pair_d.append((rim_dist + is_bolt_penalty - cav_match_bonus, dist, ni, txt, g))
            pair_d.sort(key=lambda x: (x[0], x[1]))
            used_ni = set()
            used_gi = set()
            for _, dist, ni, txt, g in pair_d:
                if ni in used_ni or id(g) in used_gi:
                    continue
                used_ni.add(ni)
                used_gi.add(id(g))
                matched_all.append((fn, ni, txt, g))
                t_norm = _normalize_cav_key(txt)
                score += 1000.0 - dist
                if not g.is_mounting:
                    score += 80.0
                if t_norm and g.cavity_file and _normalize_cav_key(g.cavity_file) == t_norm:
                    score += 200.0
        return len(matched_all), score, matched_all

    pref_cfgs: List[Tuple[int, int, int, float, float, float]] = []
    if prt_meta.get("creo_xform"):
        pref_cfgs.append(tuple(prt_meta["creo_xform"]))
    for c in [(-1, 1, 1, 0.0, -H, -D), (1, -1, -1, 0.0, 0.0, 0.0), (1, 1, 1, 0.0, 0.0, 0.0)]:
        if c not in pref_cfgs:
            pref_cfgs.append(c)

    best_key = (-1, -1e18)
    best_cfg = pref_cfgs[0]
    best_matched: List[Tuple[str, int, str, FeatureGroup]] = []
    tried = set()
    for cfg in pref_cfgs:
        tried.add(cfg)
        n_m, sc, mp = _eval_cfg(cfg)
        if (n_m, sc) > best_key:
            best_key = (n_m, sc)
            best_cfg = cfg
            best_matched = mp

    if best_key[0] < len(valid_notes):
        for sx in (1, -1):
            for sy in (1, -1):
                for sz in (1, -1):
                    for ox in (0.0, -W):
                        for oy in (0.0, -H):
                            for oz in (0.0, -D):
                                cfg = (sx, sy, sz, ox, oy, oz)
                                if cfg in tried:
                                    continue
                                tried.add(cfg)
                                n_m, sc, mp = _eval_cfg(cfg)
                                if (n_m, sc) > best_key:
                                    best_key = (n_m, sc)
                                    best_cfg = cfg
                                    best_matched = mp

    # PRT 3D 주석의 실제 투영 좌표 저장 (2D에서 원위치 그대로 표기)
    projected_notes: List[Dict] = []
    for nt in valid_notes:
        p_u = _xform_pt(nt["point_creo"], best_cfg)
        fn = _detect_note_face(p_u)
        if not fn:
            continue
        projected_notes.append({
            "face": fn,
            "text": nt["text"].strip(),
            "xy": project_to_view(fn, p_u, dims),
            "name": nt["name"],
        })
    prt_meta["projected_annot_notes"] = projected_notes

    for fn, _, txt, g in best_matched:
        face_port_names[(fn, id(g))] = txt
        annotated_on_face.add((fn, id(g)))
        if fn == g.entry_face:
            g.port_name = txt
            g.annotation_name = txt
        if g.is_mounting and g.mount_kind == "TAP":
            g.is_mounting = False
            g.mount_kind = ""

    if annotated_on_face:
        prt_meta["bound_annot_note_cnt"] = len(annotated_on_face)
    return annotated_on_face


def _has_opposite_face_machining(
    g: FeatureGroup,
    fn: str,
    dims: Tuple[float, float, float],
    cone_segs: List[ConeSeg],
    engraved_on_face: set,
    annotated_on_face: set,
) -> bool:
    """양면 개방 홀의 반대면(fn != g.entry_face)에 실제 가공(각인/주석/PF/PT/M7/카운터보어)이 존재하는지 판별."""
    if g.entry_face == fn or g.entry_face == "INTERNAL" or g.is_mounting or fn not in g.open_faces:
        return False
    if (fn, id(g)) in engraved_on_face or (fn, id(g)) in annotated_on_face:
        return True
    if _detect_entry_std_port_on_face(g, fn, dims, max_depth=22.0) is not None:
        return True
    if _detect_entry_pt_port_on_face(g, fn, dims, cone_segs) is not None:
        return True
    segs_d = []
    for s in g.segs:
        d0 = _depth_from_face_3d(s.p0, fn, dims)
        d1 = _depth_from_face_3d(s.p1, fn, dims)
        segs_d.append((min(d0, d1), max(d0, d1), s.dia))
    segs_d.sort(key=lambda x: (x[0], -x[2]))
    if len(segs_d) >= 2 and segs_d[0][0] <= 0.15 and segs_d[0][1] <= 25.0 and segs_d[0][2] > segs_d[1][2] + 2.0:
        return True
    return False


def assign_port_names(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
    engravings: List[EngravingStroke],
    prt_meta: Dict,
    cone_segs: Optional[List[ConeSeg]] = None,
) -> Tuple[Dict[Tuple[str, int], str], set]:
    """각인 OCR → font3d 스냅 → 면별 1:1 매칭 → 미표기 포트 M1, M2, ... 순차 부여.
    반환: (face_port_names, engraved_on_face)
    """
    face_port_names: Dict[Tuple[str, int], str] = {}
    engraved_on_face: set = set()
    font3d_pool: List[str] = list(prt_meta.get("font3d_texts", []))
    # 대칭 포트명 자동 보강 (예: B3만 추출됐을 때 A3 후보 추가 -> OCR AS->A3 오인식 방지)
    _sym_pairs = [
        ("A1", "B1"), ("A2", "B2"), ("A3", "B3"), ("A4", "B4"),
        ("P1", "P2"), ("GA", "GB"), ("C1", "C2"), ("V1", "V2"),
    ]
    _pool_set = set(font3d_pool)
    for _pa, _pb in _sym_pairs:
        if _pa in _pool_set and _pb not in _pool_set:
            font3d_pool.append(_pb)
            _pool_set.add(_pb)
        elif _pb in _pool_set and _pa not in _pool_set:
            font3d_pool.append(_pa)
            _pool_set.add(_pa)
    glyph_chars, glyph_mat = _build_glyph_templates()

    # 1) 면별 각인 군집화 (4.5 mm 이내 연결 요소)
    by_f: Dict[str, List[Tuple[Tuple[float, float], Tuple[float, float]]]] = defaultdict(list)
    for eg in engravings:
        by_f[eg.face].append((project_to_view(eg.face, eg.p0, dims), project_to_view(eg.face, eg.p1, dims)))

    matched_g_on_face: Dict[str, set] = defaultdict(set)
    for fn, segs in by_f.items():
        n = len(segs)
        boxes = [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for a, b in segs]
        par = list(range(n))

        def find(i: int) -> int:
            while par[i] != i:
                par[i] = par[par[i]]
                i = par[i]
            return i

        for i in range(n):
            for j in range(i + 1, n):
                if (
                    boxes[i][0] - 4.5 <= boxes[j][2] and boxes[j][0] - 4.5 <= boxes[i][2]
                    and boxes[i][1] - 4.5 <= boxes[j][3] and boxes[j][1] - 4.5 <= boxes[i][3]
                ):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        par[ri] = rj
        cl_map: Dict[int, List[int]] = defaultdict(list)
        for i in range(n):
            cl_map[find(i)].append(i)

        cand_groups = [g for g in groups if g.entry_face != "INTERNAL" and (g.entry_face == fn or fn in g.open_faces)]
        # 각인 군집 ↔ 홀 1:1 최근접 매칭 (거리 제한 <= max_r + 24mm)
        cl_items = []
        for idxs in cl_map.values():
            x0 = min(boxes[i][0] for i in idxs); x1 = max(boxes[i][2] for i in idxs)
            y0 = min(boxes[i][1] for i in idxs); y1 = max(boxes[i][3] for i in idxs)
            if max(x1 - x0, y1 - y0) > 28.0:
                continue  # 긴 모델명 각인(예: NG10-B-POPPET) 제외
            cl_segs = [segs[i] for i in idxs]
            txt = _ocr_engraving_cluster(cl_segs, glyph_chars, glyph_mat, font3d_pool)
            if not txt:
                continue
            cl_items.append((0.5 * (x0 + x1), 0.5 * (y0 + y1), txt))

        pair_d = []
        for ci, (cx, cy, txt) in enumerate(cl_items):
            for g in cand_groups:
                gx, gy = project_to_view(fn, g.anchor, dims)
                max_r = max((s.r for s in g.segs), default=5.0)
                dist = math.hypot(gx - cx, gy - cy)
                if dist <= max_r + 24.0:
                    # 원 외곽 테두리에서의 거리 우선 (취부홀·소형 플러그 홀보다 주 포트가 우선 매칭!)
                    rim_dist = max(0.0, dist - max_r)
                    is_bolt_penalty = 12.0 if (g.is_mounting or "BOLT" in g.work_spec or "(CB)" in g.work_spec and g.thru) else 0.0
                    is_plug_penalty = 4.5 if (not g.is_cavity and g.cavity_file in ("PF1/8", "M7 PLUG")) else 0.0
                    pair_d.append((rim_dist + is_bolt_penalty + is_plug_penalty, dist, ci, g))
        pair_d.sort(key=lambda x: (x[0], x[1]))
        used_cl = set()
        for _, _, ci, g in pair_d:
            if ci in used_cl or id(g) in matched_g_on_face[fn]:
                continue
            txt = cl_items[ci][2]
            used_cl.add(ci)
            matched_g_on_face[fn].add(id(g))
            face_port_names[(fn, id(g))] = txt
            engraved_on_face.add((fn, id(g)))
            # 진입면(entry_face)과 일치할 때만 대표 port_name/is_engraved 갱신! (반대면 E1이 CAV-3M 덮어쓰기 차단!)
            if fn == g.entry_face:
                g.port_name = txt
                g.is_engraved = True
                if g.is_mounting and g.mount_kind == "TAP":
                    g.is_mounting = False
                    g.mount_kind = ""

    # 1-5) Creo .prt 모델트리 사용자 지정 피처명(밸브 모델코드 등) 1:1 매칭 (M1.. 번호 소비 전에 적용!)
    n_mt = bind_model_tree_names(groups, dims, prt_meta, face_port_names, cone_segs=cone_segs)
    if n_mt > 0:
        prt_meta["bound_model_tree_cnt"] = n_mt

    # 1-6) Creo .prt 3D 주석(#Notes) 매칭 — 모델트리 이름과 둘 다 있으면 주석이 최우선!
    annotated_on_face = bind_annotation_notes(groups, dims, prt_meta, face_port_names, cone_segs=cone_segs)

    # 1-7) 반대면 실제 가공(각인/주석/PF/PT/M7 PLUG/카운터보어) 집합 산출
    opp_machined_on_face: set = set()
    _cone_list = cone_segs or []
    for g in groups:
        for fn in g.open_faces:
            if _has_opposite_face_machining(g, fn, dims, _cone_list, engraved_on_face, annotated_on_face):
                opp_machined_on_face.add((fn, id(g)))
    prt_meta["annotated_on_face"] = annotated_on_face
    prt_meta["opp_machined_on_face"] = opp_machined_on_face

    # 2) 미각인 그룹 번호 배정: 취부자리 -> HOLE/TAP, 캐비티 -> 파일명, 그 외 미표기 포트 -> M1, M2, ...
    face_ord = {"TOP": 0, "FRONT": 1, "BOTTOM": 2, "LEFT": 3, "RIGHT": 4, "BACK": 5}
    external = [g for g in groups if g.entry_face != "INTERNAL"]
    external.sort(key=lambda g: (face_ord.get(g.entry_face, 9), round(g.anchor[0], 1), round(g.anchor[1], 1), round(g.anchor[2], 1)))
    m_idx = 0
    for g in external:
        if not g.port_name:
            if g.is_mounting:
                g.port_name = g.mount_kind  # "HOLE" 또는 "TAP" (M# 절대 미부여!)
            elif g.is_cavity and g.cavity_file:
                g.port_name = g.cavity_file
            else:
                m_idx += 1
                g.port_name = f"M{m_idx}"
        if (g.entry_face, id(g)) not in face_port_names:
            face_port_names[(g.entry_face, id(g))] = g.port_name
    # 반대면 가공 포트(각인/주석/반대면 모델트리명 없는 PF/PT 등)는 진입면명 대신 별도 M# 부여
    for g in external:
        for fn in sorted(g.open_faces, key=lambda x: face_ord.get(x, 9)):
            if fn == g.entry_face:
                continue
            if (fn, id(g)) in face_port_names:
                continue
            if (fn, id(g)) in opp_machined_on_face and not (fn == "BOTTOM" and g.bottom_oring):
                m_idx += 1
                face_port_names[(fn, id(g))] = f"M{m_idx}"
            else:
                face_port_names[(fn, id(g))] = g.port_name
    return face_port_names, engraved_on_face


# =============================================================================
# 3. 제3각법 6면 투영 좌표 함수
# =============================================================================
def project_to_view(view: str, p: np.ndarray, dims: Tuple[float, float, float]) -> Tuple[float, float]:
    """매니폴드 로컬 (u,v,w) -> 각 뷰의 좌하단 (0,0) 기준 2D (vx, vy)."""
    W, H, D = dims
    u, v, w = float(p[0]), float(p[1]), float(p[2])
    if view == "FRONT":  return (u, H - v)
    if view == "TOP":    return (u, w)
    if view == "BOTTOM": return (u, D - w)
    if view == "LEFT":   return (D - w, H - v)
    if view == "RIGHT":  return (w, H - v)
    if view == "BACK":   return (W - u, H - v)
    raise ValueError(view)


def view_normal_axis(view: str) -> np.ndarray:
    if view in ("FRONT", "BACK"):   return np.array([0.0, 0.0, 1.0])
    if view in ("TOP", "BOTTOM"):   return np.array([0.0, 1.0, 0.0])
    if view in ("LEFT", "RIGHT"):   return np.array([1.0, 0.0, 0.0])
    raise ValueError(view)


def view_size(view: str, dims: Tuple[float, float, float]) -> Tuple[float, float]:
    W, H, D = dims
    if view in ("FRONT", "BACK"): return (W, H)
    if view in ("TOP", "BOTTOM"): return (W, D)
    if view in ("LEFT", "RIGHT"): return (D, H)
    raise ValueError(view)


# =============================================================================
# 4. AutoCAD R2004 (AC1018) DXF 생성 (LIMSCO 템플릿 + 반대편 은선 제거 + 가공표 + 표제란)
# =============================================================================
_INSTALLED_CAD_FONTS_CACHE: Optional[Tuple[set, set, set]] = None


def _get_installed_cad_fonts() -> Tuple[set, set, set]:
    """AutoCAD LT 2015 Fonts/Support 및 Windows 설치 글꼴 스캔 (캐싱).
    반환: (shx_set, ttf_files, ttf_families) — 모두 소문자 정규화.
    """
    global _INSTALLED_CAD_FONTS_CACHE
    if _INSTALLED_CAD_FONTS_CACHE is not None:
        return _INSTALLED_CAD_FONTS_CACHE

    shx_set: set = set()
    ttf_files: set = set()
    ttf_families: set = set()

    shx_dirs: List[Path] = [
        Path(r"C:\Program Files\Autodesk\AutoCAD LT 2015\Fonts"),
        Path(r"C:\Program Files\Autodesk\AutoCAD LT 2015\Support"),
    ]
    pf_autodesk = Path(r"C:\Program Files\Autodesk")
    if pf_autodesk.exists():
        for d in pf_autodesk.glob("AutoCAD*"):
            if (d / "Fonts").exists():
                shx_dirs.append(d / "Fonts")
            if (d / "Support").exists():
                shx_dirs.append(d / "Support")
    appdata = Path.home() / "AppData" / "Roaming" / "Autodesk"
    if appdata.exists():
        for sup in appdata.glob("AutoCAD*/*/*/Support"):
            shx_dirs.append(sup)

    for d in shx_dirs:
        if not d.exists():
            continue
        for p in d.glob("*.shx"):
            nm = p.name.lower()
            shx_set.add(nm)
            shx_set.add(p.stem.lower())

    win_fonts = Path(r"C:\Windows\Fonts")
    if win_fonts.exists():
        for ext in ("*.ttf", "*.ttc", "*.otf", "*.TTF", "*.TTC", "*.OTF"):
            for p in win_fonts.glob(ext):
                ttf_files.add(p.name.lower())

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as k:
                n_vals = winreg.QueryInfoKey(k)[1]
                for i in range(n_vals):
                    nm, val, _ = winreg.EnumValue(k, i)
                    if val:
                        ttf_files.add(Path(str(val)).name.lower())
                    clean = re.sub(r"\s*\((?:truetype|opentype|all res)\)\s*$", "", str(nm), flags=re.I)
                    for part in clean.split("&"):
                        fam = part.strip().lower()
                        if fam:
                            ttf_families.add(fam)
                            for suf in (" bold", " italic", " bold italic", " semilight", " light", " regular", " narrow"):
                                if fam.endswith(suf):
                                    ttf_families.add(fam[: -len(suf)].strip())
        except Exception:
            pass

    _INSTALLED_CAD_FONTS_CACHE = (shx_set, ttf_files, ttf_families)
    return _INSTALLED_CAD_FONTS_CACHE


def _sanitize_dxf_fonts(doc: ezdxf.document.Drawing) -> int:
    """DXF 내 모든 TEXTSTYLE 및 MTEXT 인라인 \\f 글꼴이 실제 설치된 글꼴인지 검사하고, 미설치 글꼴은 안전 대체 글꼴로 치환."""
    shx_set, ttf_files, ttf_families = _get_installed_cad_fonts()
    fallback_shx = "romans.shx" if "romans.shx" in shx_set else ("txt.shx" if "txt.shx" in shx_set else "")
    fallback_big = "whgtxt.shx" if "whgtxt.shx" in shx_set else ("whgdtxt.shx" if "whgdtxt.shx" in shx_set else "")
    fallback_ttf_file = "malgun.ttf" if "malgun.ttf" in ttf_files else ("arial.ttf" if "arial.ttf" in ttf_files else "")
    fallback_ttf_fam = "Malgun Gothic" if "malgun gothic" in ttf_families else "Arial"

    def _font_token_ok(tok: str) -> bool:
        t = tok.strip().lower()
        if not t:
            return True
        if t in shx_set or (t + ".shx") in shx_set:
            return True
        if t in ttf_files or t in ttf_families:
            return True
        return False

    replaced = 0
    for st in doc.styles:
        fnt = (st.dxf.font or "").strip()
        big = (st.dxf.bigfont or "").strip()
        try:
            ext_fam, ext_it, ext_bd = st.get_extended_font_data()
        except Exception:
            ext_fam, ext_it, ext_bd = ("", False, False)
        ext_fam_s = (ext_fam or "").strip()

        if ext_fam_s:
            ext_ok = ext_fam_s.lower() in ttf_families
            fnt_ttf_ok = bool(fnt) and fnt.lower() in ttf_files
            if not ext_ok and not fnt_ttf_ok:
                st.dxf.font = fallback_ttf_file
                st.dxf.bigfont = ""
                try:
                    st.set_extended_font_data(fallback_ttf_fam, italic=False, bold=False)
                except Exception:
                    pass
                replaced += 1
                continue

        if fnt and not _font_token_ok(fnt):
            st.dxf.font = fallback_shx
            replaced += 1

        if big and big.lower() not in shx_set and (big.lower() + ".shx") not in shx_set:
            st.dxf.bigfont = fallback_big
            replaced += 1

    def _fix_inline_font(match: re.Match) -> str:
        nonlocal replaced
        raw_f = match.group(1).strip()
        parts = [p.strip() for p in raw_f.split(",") if p.strip()]
        if parts and all(_font_token_ok(p) for p in parts):
            return match.group(0)
        replaced += 1
        return f"\\f{fallback_ttf_fam}"

    inline_re = re.compile(r"\\f([^|;]+)(?=[|;])")
    containers = [doc.modelspace()] + list(doc.blocks)
    seen_e = set()
    for cont in containers:
        for e in cont:
            if e.dxftype() != "MTEXT":
                continue
            eh = e.dxf.get("handle", id(e))
            if eh in seen_e:
                continue
            seen_e.add(eh)
            orig_t = e.text
            if "\\f" in orig_t:
                new_t = inline_re.sub(_fix_inline_font, orig_t)
                if new_t != orig_t:
                    e.text = new_t
    return replaced


def _load_template_dxf(template_path: Path) -> ezdxf.document.Drawing:
    if template_path.suffix.lower() == ".dwg":
        accore = next((p for p in ACCORE_CANDIDATES if Path(p).exists()), None)
        if not accore:
            raise FileNotFoundError("DWG 템플릿 변환에 필요한 accoreconsole.exe 를 찾을 수 없습니다.")
        STAGE_DWG.mkdir(parents=True, exist_ok=True)
        s_dwg = STAGE_DWG / "tpl_in.dwg"
        s_dxf = STAGE_DWG / "tpl_out.dxf"
        s_scr = STAGE_DWG / "tpl_to_dxf.scr"
        if s_dxf.exists():
            s_dxf.unlink()
        shutil.copy2(template_path, s_dwg)
        s_scr.write_bytes(f'_.DXFOUT\r\n"{s_dxf}"\r\n16\r\n_.QUIT\r\n_Y\r\n'.encode("ascii"))
        subprocess.run(
            [accore, "/i", str(s_dwg), "/s", str(s_scr)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not s_dxf.exists():
            raise RuntimeError(f"DWG 템플릿 DXF 변환 실패: {template_path}")
        doc = ezdxf.readfile(str(s_dxf))
        # LAYOUT 외 원거리 더미 엔티티 정리
        msp = doc.modelspace()
        rm = []
        for e in msp:
            t = e.dxftype()
            if t == "INSERT" and e.dxf.name == "LAYOUT":
                continue
            if t in ("TEXT", "MTEXT"):
                ix, iy = e.dxf.insert.x, e.dxf.insert.y
                s = (e.dxf.text if t == "TEXT" else e.plain_text()).strip()
                if 73200 <= ix <= 74350 and 27300 <= iy <= 28150 and s:
                    continue
            rm.append(e)
        for e in rm:
            msp.delete_entity(e)
        return doc
    return ezdxf.readfile(str(template_path))


def _seg_seg_dist_3d(
    p0: np.ndarray, p1: np.ndarray, q0: np.ndarray, q1: np.ndarray
) -> Tuple[float, np.ndarray]:
    """두 3D 선분 [p0, p1], [q0, q1] 간 최단 거리 및 최근접 중점."""
    u = p1 - p0
    v = q1 - q0
    w = p0 - q0
    a = float(np.dot(u, u))
    b = float(np.dot(u, v))
    c = float(np.dot(v, v))
    d = float(np.dot(u, w))
    e = float(np.dot(v, w))
    denom = a * c - b * b
    if denom < 1e-8:
        sc = 0.0
        tc = (e / c) if c > 1e-8 else 0.0
    else:
        sc = (b * e - c * d) / denom
        tc = (a * e - b * d) / denom
    sc = max(0.0, min(1.0, sc))
    tc = max(0.0, min(1.0, tc))
    pc = p0 + sc * u
    qc = q0 + tc * v
    if sc in (0.0, 1.0) and c > 1e-8:
        tc = max(0.0, min(1.0, float(np.dot(pc - q0, v) / c)))
        qc = q0 + tc * v
    if tc in (0.0, 1.0) and a > 1e-8:
        sc = max(0.0, min(1.0, float(np.dot(qc - p0, u) / a)))
        pc = p0 + sc * u
    return float(np.linalg.norm(pc - qc)), 0.5 * (pc + qc)


def _groups_intersect_3d(ga: FeatureGroup, gb: FeatureGroup) -> Tuple[bool, Optional[np.ndarray]]:
    """두 FeatureGroup의 원통 세그먼트가 3D 공간에서 교차하는지 판정."""
    for sa in ga.segs:
        for sb in gb.segs:
            dist, mid = _seg_seg_dist_3d(sa.p0, sa.p1, sb.p0, sb.p1)
            if dist <= (sa.r + sb.r) * 0.95 + 0.5:
                return True, mid
    return False, None


def _select_smart_hidden_groups(
    groups: List[FeatureGroup],
    dims: Tuple[float, float, float],
) -> Dict[str, set]:
    """실제 발주도면 6종 학습 기반 투상도별 은선(DAS) 선별:
    1) 취부홀(HOLE/TAP) 측면 은선 제외
    2) 중요부(카트리지 캐비티)는 수직 축쌍 2곳의 가까운 투상도에 표시
    3) 경사드릴(INTERNAL & is_oblique)은 실형이 보이는 가장 가까운 1곳에 표시
    4) 일반 유로·포트·플러그는 3D 직교 교차평면 보너스 + 근접도로 최적 1곳(조건부 2곳)에만 표시
    """
    W, H, D = dims
    vnorms = {
        "FRONT": np.array([0.0, 0.0, 1.0]),
        "BACK": np.array([0.0, 0.0, -1.0]),
        "TOP": np.array([0.0, 1.0, 0.0]),
        "BOTTOM": np.array([0.0, -1.0, 0.0]),
        "LEFT": np.array([1.0, 0.0, 0.0]),
        "RIGHT": np.array([-1.0, 0.0, 0.0]),
    }
    axis_pairs = [("FRONT", "BACK"), ("LEFT", "RIGHT"), ("TOP", "BOTTOM")]
    pref = {"FRONT": 0, "BACK": 1, "BOTTOM": 2, "LEFT": 3, "RIGHT": 4, "TOP": 5}

    def _view_thick(vn: str) -> float:
        if vn in ("FRONT", "BACK"):
            return D
        if vn in ("TOP", "BOTTOM"):
            return H
        return W

    def _nearest_view_in_pair(pt: np.ndarray, pair: Tuple[str, str]) -> Tuple[str, float, float]:
        va, vb = pair
        da = _depth_from_face_3d(pt, va, dims)
        db = _depth_from_face_3d(pt, vb, dims)
        t_blk = max(_view_thick(va), 1e-6)
        if abs(da - db) <= 1.0:
            v = va if pref[va] <= pref[vb] else vb
            d_min = min(da, db)
            return v, d_min / t_blk, d_min
        if da < db:
            return va, da / t_blk, da
        return vb, db / t_blk, db

    def _group_mid_3d(g: FeatureGroup) -> np.ndarray:
        ts = [float(np.dot(pt - g.anchor, g.axis)) for s in g.segs for pt in (s.p0, s.p1)]
        return g.anchor + 0.5 * (min(ts) + max(ts)) * g.axis

    # 3D 직교 교차평면(L/T 분기 실형 투상도) 보너스 계산
    ext = [g for g in groups if g.entry_face != "INTERNAL" and not g.is_mounting and g.segs]
    junc_score: Dict[int, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for i in range(len(ext)):
        ga = ext[i]
        for j in range(i + 1, len(ext)):
            gb = ext[j]
            if abs(float(np.dot(ga.axis, gb.axis))) > 0.15:
                continue
            hit, jpt = _groups_intersect_3d(ga, gb)
            if not hit or jpt is None:
                continue
            cross = np.cross(ga.axis, gb.axis)
            cn = float(np.linalg.norm(cross))
            if cn < 0.5:
                continue
            cross /= cn
            for pair in axis_pairs:
                if abs(float(np.dot(cross, vnorms[pair[0]]))) > 0.9:
                    vn, _, _ = _nearest_view_in_pair(jpt, pair)
                    ba = 45.0 if gb.is_cavity else (30.0 if gb.is_engraved else 22.0)
                    bb = 45.0 if ga.is_cavity else (30.0 if ga.is_engraved else 22.0)
                    junc_score[id(ga)][vn] = max(junc_score[id(ga)][vn], ba)
                    junc_score[id(gb)][vn] = max(junc_score[id(gb)][vn], bb)
                    break

    selected: Dict[str, set] = {vn: set() for vn in vnorms}

    for g in groups:
        if g.is_mounting or not g.segs:
            continue
        mid = _group_mid_3d(g)

        # 경사드릴(A-2 승격 단독 경사포트 포함, 비경사 내부 분할 조각은 제외)
        if any(s.is_oblique for s in g.segs):
            for pair in axis_pairs:
                if abs(float(np.dot(g.axis, vnorms[pair[0]]))) < 0.15:
                    vn, _, _ = _nearest_view_in_pair(mid, pair)
                    selected[vn].add(id(g))
            continue
        if g.entry_face == "INTERNAL":
            continue

        # 카트리지 캐비티(중요부): 직교 2개 축쌍에서 각각 가까운 투상도
        if g.is_cavity:
            for pair in axis_pairs:
                if abs(float(np.dot(g.axis, vnorms[pair[0]]))) > 0.9:
                    continue
                vn, _, _ = _nearest_view_in_pair(mid, pair)
                selected[vn].add(id(g))
            continue

        # 일반 유로/포트/플러그: 근접도 + 교차평면 보너스 최고점 1곳 (조건부 2곳)
        cands = []
        for pair in axis_pairs:
            if abs(float(np.dot(g.axis, vnorms[pair[0]]))) > 0.9:
                continue
            vn, rat, d_mm = _nearest_view_in_pair(mid, pair)
            jb = junc_score[id(g)].get(vn, 0.0)
            view_bias = 4.0 if vn in ("FRONT", "BACK") else (2.0 if vn in ("BOTTOM", "LEFT", "RIGHT") else -6.0)
            sc = (1.0 - rat) * 80.0 + jb + view_bias
            cands.append((sc, vn, rat, d_mm, jb))
        cands.sort(key=lambda x: -x[0])
        if cands:
            _, best_vn, best_rat, _, best_jb = cands[0]
            _, core_d = _group_total_len_and_core(g)
            if best_jb > 0 or best_rat <= 0.42 or g.thru or core_d >= 12.0:
                selected[best_vn].add(id(g))
            if len(cands) >= 2:
                _, vn2, rat2, _, jb2 = cands[1]
                if jb2 >= 40.0 and rat2 <= 0.25 and (g.thru or core_d >= 12.0):
                    selected[vn2].add(id(g))

    return selected


def build_2d_dxf(
    out_dxf: Path,
    dims: Tuple[float, float, float],
    cyls: List[CylSeg],
    groups: List[FeatureGroup],
    title: str,
    dwg_no: str,
    material: str,
    author: str,
    template_path: Optional[Path] = None,
    hide_opposite: bool = True,
    hidden_mode: str = "smart",
    extra_meta: Optional[Dict] = None,
) -> ezdxf.document.Drawing:
    W, H, D = dims
    extra_meta = extra_meta or {}
    cone_segs: List[ConeSeg] = extra_meta.get("cone_segs", [])
    torus_segs: List[TorusSeg] = extra_meta.get("torus_segs", [])
    face_extra_edges: List[FaceExtraEdge] = extra_meta.get("face_extra_edges", [])
    engravings: List[EngravingStroke] = extra_meta.get("engravings", [])
    brep_faces: List[BRepFace] = extra_meta.get("brep_faces", [])
    face_port_names: Dict[Tuple[str, int], str] = extra_meta.get("face_port_names", {})
    engraved_on_face: set = extra_meta.get("engraved_on_face", set())
    annotated_on_face: set = extra_meta.get("annotated_on_face", set())
    opp_machined_on_face: set = extra_meta.get("opp_machined_on_face", set())
    projected_annot_notes: List[Dict] = extra_meta.get("projected_annot_notes", [])
    prt_hole_bboxes_uvw = extra_meta.get("prt_meta", {}).get("prt_hole_bboxes_uvw", [])
    use_tpl = template_path is not None and template_path.exists()

    # 각인 바닥 면 2D bbox 캐시 (외곽 평면 각인 내부 루프 필터링용 — 개별 선분이 아닌 면 전체 bbox!)
    eng_2d_boxes_by_view: Dict[str, List[Tuple[float, float, float, float]]] = defaultdict(list)
    for bf in brep_faces:
        if bf.is_engraving_bottom and bf.eng_face:
            c0 = project_to_view(bf.eng_face, bf.bbox_min, dims)
            c1 = project_to_view(bf.eng_face, bf.bbox_max, dims)
            eng_2d_boxes_by_view[bf.eng_face].append((
                min(c0[0], c1[0]), min(c0[1], c1[1]),
                max(c0[0], c1[0]), max(c0[1], c1[1]),
            ))

    if use_tpl:
        doc = _load_template_dxf(template_path)
        n_f_fix = _sanitize_dxf_fonts(doc)
        if n_f_fix > 0:
            print(f"  [FONT] 템플릿 미설치 글꼴 {n_f_fix}건 자동 대체 완료")
    else:
        doc = ezdxf.new("R2004")

    if not use_tpl:
        doc.units = units.MM
        doc.header["$INSUNITS"] = 4
        doc.header["$LTSCALE"] = 10.0

    # 표준 선종류 (없는 것만 추가 — 템플릿 설정값 100% 보존!)
    lt_defs = {
        "CENTER": ("Center ____ _ ____ _", [1.0, 0.6, -0.15, 0.1, -0.15]),
        "DASHED": ("Dashed __ __ __ __", [0.6, 0.38, -0.22]),
        "PHANTOM": ("Phantom ______ _ _", [1.2, 0.6, -0.15, 0.1, -0.15, 0.1, -0.15]),
    }
    for name, (desc, pat) in lt_defs.items():
        if name not in doc.linetypes:
            doc.linetypes.new(name, dxfattribs={"description": desc, "pattern": pat})

    # 사내 표준 레이어 (없는 것만 추가 — 템플릿 기존 레이어 속성 100% 보존!)
    for lname, color, ltype in LAYER_SPECS:
        if lname not in doc.layers:
            doc.layers.new(lname, dxfattribs={"color": color, "linetype": ltype})

    # 템플릿 미사용 시에만 Standard 폰트 / AM_ANSI 치수 스타일 생성
    if not use_tpl:
        if "Standard" in doc.styles:
            doc.styles.get("Standard").dxf.font = "malgun.ttf"
            doc.styles.get("Standard").dxf.height = 6.5
    if "AM_ANSI" not in doc.dimstyles:
        ds = doc.dimstyles.new("AM_ANSI")
        ds.dxf.dimtxsty = "Standard"
        ds.dxf.dimtxt = 0.12
        ds.dxf.dimasz = 0.12
        ds.dxf.dimexo = 0.05
        ds.dxf.dimexe = 0.10
        ds.dxf.dimclrd = 256
        ds.dxf.dimclre = 256
        ds.dxf.dimclrt = 2
        ds.dxf.dimzin = 7
        ds.dxf.dimgap = 0.06
    dimstyle_name = "AM_ANSI"
    # LCD-CHS-26-41088.dwg 실측 DSTYLE 오버라이드 (빨강 연장선 + 수평 노랑 문자 h=6.5)
    ord_override = {
        "dimasz": 2.5,
        "dimexo": 1.0,
        "dimexe": 1.5,
        "dimtih": 0,
        "dimtoh": 0,
        "dimtad": 0,
        "dimzin": 9,
        "dimtxt": 6.5,
        "dimclrd": 1,
        "dimclre": 1,
        "dimclrt": 2,
        "dimdec": 2,
        "dimtdec": 2,
        "dimgap": 1.0,
        "dimdsep": ord("."),
    }

    msp = doc.modelspace()

    # CylSeg / ConeSeg / TorusSeg -> FeatureGroup 역매핑 (반대편 가공부 은선 제거 일관 적용)
    cyl_to_group: Dict[int, FeatureGroup] = {}
    for g in groups:
        for s in g.segs:
            cyl_to_group[id(s)] = g

    def _find_coaxial_group(pt: np.ndarray, ax: np.ndarray) -> Optional[FeatureGroup]:
        best_g = None
        best_d = 999.0
        for g in groups:
            if abs(float(np.dot(g.axis, ax))) > 0.995:
                w_vec = pt - g.anchor
                d_ln = float(np.linalg.norm(w_vec - np.dot(w_vec, g.axis) * g.axis))
                if d_ln < 0.45:
                    # 1D 축상 가장 가까운 세그먼트 거리 (B_TOP vs B_BOT 구별!)
                    t_pt = float(np.dot(pt - g.anchor, g.axis))
                    d_ax = 999.0
                    for s in g.segs:
                        ta = float(np.dot(s.p0 - g.anchor, g.axis))
                        tb = float(np.dot(s.p1 - g.anchor, g.axis))
                        lo, hi = min(ta, tb), max(ta, tb)
                        gap_s = 0.0 if lo <= t_pt <= hi else min(abs(t_pt - lo), abs(t_pt - hi))
                        d_ax = min(d_ax, gap_s)
                    if d_ax < best_d:
                        best_d = d_ax
                        best_g = g
        return best_g if best_d <= 9.5 else None

    cone_to_group: Dict[int, Optional[FeatureGroup]] = {
        id(cn): _find_coaxial_group(0.5 * (cn.p0 + cn.p1), cn.axis) for cn in cone_segs
    }
    torus_to_group: Dict[int, Optional[FeatureGroup]] = {
        id(tr): _find_coaxial_group(tr.center + 0.5 * (tr.t0 + tr.t1) * tr.axis, tr.axis) for tr in torus_segs
    }

    # 블라인드 홀 중 교차 유로에 의해 STEP에서 118° 원뿔 날끝이 잘린 경우 보완용 3D 팁 좌표 사전 산출
    synth_tip_by_gid: Dict[int, Tuple[np.ndarray, np.ndarray, np.ndarray, float]] = {}
    for g in groups:
        if g.entry_face == "INTERNAL" or g.thru or g.is_mounting or g.is_1sh10 or not g.segs:
            continue
        if any(s.is_oblique for s in g.segs):
            continue
        deepest = max(
            ((max(_depth_from_face_3d(s.p0, g.entry_face, dims), _depth_from_face_3d(s.p1, g.entry_face, dims)), s.r)
             for s in g.segs),
            key=lambda x: x[0],
        )
        d_max, r_core = deepest[0], deepest[1]
        if d_max < 5.0 or r_core < 1.0:
            continue
        # 이미 STEP에 118° 원뿔 날끝이 있으면 중복 보완 금지
        has_tip_cone = False
        for cn in cone_segs:
            if cone_to_group.get(id(cn)) is not g:
                continue
            if 45.0 <= cn.semi_deg <= 70.0 and min(cn.r0, cn.r1) <= 0.35:
                dc0 = _depth_from_face_3d(cn.p0, g.entry_face, dims)
                dc1 = _depth_from_face_3d(cn.p1, g.entry_face, dims)
                if min(dc0, dc1) >= d_max - 0.8:
                    has_tip_cone = True
                    break
        if has_tip_cone:
            continue
        in_dir = -VIEW_OUT_NORMAL[g.entry_face]
        ax_g = int(np.argmax(np.abs(in_dir)))
        dim_ax = float(dims[ax_g])
        tip_h = r_core / math.tan(math.radians(59.0))
        d_sh: Optional[float] = None
        d_tip: Optional[float] = None
        # PRT 원본 BBox(has_118=True) 우선 참조
        best_prt_tip = 0.0
        for lo_b, hi_b, ax_f, dia_b, h118 in prt_hole_bboxes_uvw:
            if not h118 or ax_f != ax_g or abs(dia_b - 2.0 * r_core) > 0.6:
                continue
            mid_b = 0.5 * (lo_b + hi_b)
            diff_b = mid_b - g.anchor
            diff_b[ax_g] = 0.0
            if float(np.linalg.norm(diff_b)) > 1.2:
                continue
            sp_lo, sp_hi = float(lo_b[ax_g]), float(hi_b[ax_g])
            cl_lo, cl_hi = max(0.0, sp_lo), min(dim_ax, sp_hi)
            if g.entry_face in ("LEFT", "TOP", "FRONT"):
                if sp_lo > 1.5:
                    continue
                cand_tip = cl_hi
            else:
                if sp_hi < dim_ax - 1.5:
                    continue
                cand_tip = dim_ax - cl_lo
            if cand_tip <= dim_ax - 0.3 and cand_tip > best_prt_tip:
                best_prt_tip = cand_tip
        if best_prt_tip > d_max + 0.3:
            d_tip = best_prt_tip
            d_sh = max(0.5, d_tip - tip_h)
        elif d_max + tip_h <= dim_ax - 0.5:
            d_sh = d_max
            d_tip = d_max + tip_h
        if d_sh is not None and d_tip is not None and d_tip > d_sh + 0.2:
            p_max_3d = g.anchor + d_max * in_dir
            p_sh_3d = g.anchor + d_sh * in_dir
            p_tip_3d = g.anchor + d_tip * in_dir
            synth_tip_by_gid[id(g)] = (p_max_3d, p_sh_3d, p_tip_3d, r_core)

    # 각 면별 작업지시서 문구 사전 계산 (실측 문자폭·박스 크기·LAYOUT 자동 스케일 계산용)
    def _group_port_label(fn: str, g: FeatureGroup) -> str:
        return face_port_names.get((fn, id(g))) or g.port_name or g.fid

    def _build_opposite_face_spec(g: FeatureGroup, fn: str) -> str:
        """양면 개방 그룹의 반대면(fn != g.entry_face) 국부 가공 규격 자동 산출 (예: LEFT E1, BACK B1)."""
        def _fd(v: float) -> str:
            return f"{v:.0f}" if abs(v - round(v)) < 0.08 else f"{v:.1f}"

        segs_d = []
        for s in g.segs:
            d0 = _depth_from_face_3d(s.p0, fn, dims)
            d1 = _depth_from_face_3d(s.p1, fn, dims)
            segs_d.append((min(d0, d1), max(d0, d1), s.dia))
        segs_d.sort(key=lambda x: (x[0], -x[2]))

        # 진입부 동축 원뿔(PT 테이퍼 나사 PT1/8~PT1-1/2, semi_deg 1.4°~8.0°) 검사
        pt_label = _detect_entry_pt_port_on_face(g, fn, dims, cone_segs) or ""

        if pt_label and segs_d:
            # PT 나사 진입 뒤 반대편 대구경 캐비티(D > 16) 직전까지의 국부 드릴 깊이·최소 직경
            local_segs = []
            for d0, d1, dia in segs_d:
                if d0 <= 45.0 and dia <= 16.0:
                    local_segs.append((d0, d1, dia))
                elif local_segs:
                    break
            if local_segs:
                loc_l = max(x[1] for x in local_segs)
                loc_d = min(x[2] for x in local_segs)
                prt_res_pt = _resolve_prt_hole_depth_for_face(g, fn, loc_d, loc_l, dims, prt_hole_bboxes_uvw)
                if prt_res_pt is not None:
                    len_pt = "THRU" if prt_res_pt[0] else f"{round(prt_res_pt[1]):.0f}L"
                    return f"Ø{_fd(loc_d)}X{len_pt},{pt_label}"
                return f"Ø{_fd(loc_d)}X{round(loc_l):.0f}L,{pt_label}"
            return pt_label

        # 표준 PF/M7 PLUG 반대면 가공 (캐비티/1SH10뿐 아니라 양면 표준 포트 관통홀 포함)
        opp_std = _detect_entry_std_port_on_face(g, fn, dims, max_depth=22.0)
        if opp_std is not None:
            if g.is_1sh10:
                _, core_d_o = _group_total_len_and_core(g)
                tot_l_o = _smart_drill_depth(g, dims, cone_segs)
                len_s_o = "THRU" if g.thru else f"{round(tot_l_o):.0f}L"
                return f"Ø{_fd(core_d_o)}X{len_s_o},{opp_std[1]}"
            if g.is_cavity:
                split_opp = _cavity_split_vs_opposite_port(g, dims, cone_segs)
                if split_opp is not None:
                    _, _, opp_d_o, opp_l_o, opp_lbl_o = split_opp
                    prt_res_o = _resolve_prt_hole_depth_for_face(g, fn, opp_d_o, opp_l_o, dims, prt_hole_bboxes_uvw)
                    if prt_res_o is not None:
                        len_o = "THRU" if prt_res_o[0] else f"{round(prt_res_o[1]):.0f}L"
                        return f"Ø{_fd(opp_d_o)}X{len_o},{opp_lbl_o}"
                    return f"Ø{_fd(opp_d_o)}X{round(opp_l_o):.0f}L,{opp_lbl_o}"
            # 반대면 단조 감소 진입 구간 깊이/최소직경 산출 + 118° 날끝 보정
            if segs_d:
                loc_segs = [segs_d[0]]
                prev_d = segs_d[0][2]
                for seg_it in segs_d[1:]:
                    if seg_it[2] > prev_d + 0.35:
                        break
                    loc_segs.append(seg_it)
                    prev_d = seg_it[2]
                if len(loc_segs) == len(segs_d) and g.thru:
                    _, core_d_o = _group_total_len_and_core(g)
                    return f"Ø{_fd(core_d_o)}XTHRU,{opp_std[1]}"
                opp_d_o = min(x[2] for x in loc_segs)
                opp_l_o = max(x[1] for x in loc_segs)
                for cn in cone_segs:
                    if abs(float(np.dot(cn.axis, g.axis))) < 0.995:
                        continue
                    wv = cn.p0 - g.anchor
                    if float(np.linalg.norm(wv - np.dot(wv, g.axis) * g.axis)) > 0.45:
                        continue
                    if 45.0 <= cn.semi_deg <= 70.0:
                        oc0 = _depth_from_face_3d(cn.p0, fn, dims)
                        oc1 = _depth_from_face_3d(cn.p1, fn, dims)
                        lo_o, hi_o = min(oc0, oc1), max(oc0, oc1)
                        if abs(lo_o - opp_l_o) <= 0.5 and (hi_o - opp_l_o) <= 0.45 * opp_d_o + 0.8:
                            opp_l_o = max(opp_l_o, hi_o)
                prt_res_o = _resolve_prt_hole_depth_for_face(g, fn, opp_d_o, opp_l_o, dims, prt_hole_bboxes_uvw)
                if prt_res_o is not None:
                    len_o = "THRU" if prt_res_o[0] else f"{round(prt_res_o[1]):.0f}L"
                    return f"Ø{_fd(opp_d_o)}X{len_o},{opp_std[1]}"
                return f"Ø{_fd(opp_d_o)}X{round(opp_l_o):.0f}L,{opp_std[1]}"
            _, core_d_o = _group_total_len_and_core(g)
            tot_l_o = _smart_drill_depth(g, dims, cone_segs)
            len_s_o = "THRU" if g.thru else f"{round(tot_l_o):.0f}L"
            return f"Ø{_fd(core_d_o)}X{len_s_o},{opp_std[1]}"

        # 진입부 스팟페이스/카운터보어 (예: BACK B1: Ø32×2.7L + Ø18XTHRU)
        if len(segs_d) >= 2 and segs_d[0][0] <= 0.15 and segs_d[0][2] > segs_d[1][2] + 2.0:
            d_cb = segs_d[0][2]
            l_cb = segs_d[0][1] - segs_d[0][0]
            d_in = segs_d[1][2]
            ls_s = f"{l_cb:.1f}".rstrip("0").rstrip(".")
            return f"Ø{_fd(d_in)}XTHRU,Ø{_fd(d_cb)}X{ls_s}L"

        return g.work_spec or g.spec_label

    def _build_face_work_lines(fn: str) -> List[str]:
        fgs = [g for g in groups if g.entry_face == fn]
        if fn == "BOTTOM":
            for g in groups:
                if g.entry_face != "BOTTOM" and g.bottom_oring and g not in fgs:
                    fgs.append(g)
        # 반대면 개방 포트 중 각인/주석/표준포트/카운터보어 가공이 존재하는 가공부 누락 없이 포함!
        for g in groups:
            if g.entry_face != fn and g.entry_face != "INTERNAL" and not g.is_mounting:
                if ((fn, id(g)) in engraved_on_face or (fn, id(g)) in opp_machined_on_face) and g not in fgs:
                    fgs.append(g)
        if not fgs:
            return []
        by_spec: Dict[str, List[str]] = defaultdict(list)
        spec_order: List[str] = []
        for g in fgs:
            if g.entry_face != fn and ((fn, id(g)) in engraved_on_face or (fn, id(g)) in opp_machined_on_face):
                sp = _build_opposite_face_spec(g, fn)
            else:
                sp = g.work_spec or g.spec_label
            if sp not in by_spec:
                spec_order.append(sp)
            pl = _group_port_label(fn, g)
            by_spec[sp].append(pl)
        lines_out: List[str] = []
        for sp in spec_order:
            names_all = by_spec[sp]
            if names_all and all(x in ("HOLE", "TAP") for x in names_all):
                kind_lbl = names_all[0]
                lbl_grp = f"{len(names_all)}-{kind_lbl}" if len(names_all) > 1 else kind_lbl
            else:
                uniq_names: List[str] = []
                for nm in names_all:
                    if nm not in uniq_names:
                        uniq_names.append(nm)
                if len(uniq_names) >= 4 and all(re.fullmatch(r"M\d+", x) for x in uniq_names):
                    nums = sorted(int(x[1:]) for x in uniq_names)
                    if nums == list(range(nums[0], nums[-1] + 1)):
                        lbl_grp = f"M{nums[0]}~M{nums[-1]}"
                    else:
                        lbl_grp = ",".join(f"M{n}" for n in nums)
                else:
                    lbl_grp = ",".join(uniq_names)
            lines_out.append(f"{lbl_grp} : {sp}")
        return lines_out

    def _measure_mtext_mm(lines_m: List[str], h_mm: float = 7.0) -> Tuple[float, float]:
        """PIL malgun.ttf 실측 + AutoCAD 안전계수(1.18)로 정확한 mm 폭/높이 산출."""
        flat = [ln for item in lines_m for ln in item.split("\n") if ln.strip()]
        if not flat:
            return (0.0, 0.0)
        try:
            fnt = ImageFont.truetype(WIN_MALGUN, 100)
            tmp_im = Image.new("L", (16, 16), 0)
            td = ImageDraw.Draw(tmp_im)
            hb = td.textbbox((0, 0), "H", font=fnt)
            cap_h = max(1, hb[3] - hb[1])
            max_px = max(td.textbbox((0, 0), s, font=fnt)[2] - td.textbbox((0, 0), s, font=fnt)[0] for s in flat)
            w_mm = (max_px / cap_h) * h_mm * 1.12
        except Exception:
            w_mm = max(len(s) for s in flat) * h_mm * 0.85
        h_tot = len(flat) * (h_mm * 1.78)
        return (w_mm, h_tot)

    # 제3각법 6면 + 상/하/좌/우 누진치수 + 작업지시서 실측 기준 양방향 LAYOUT 자동 크기 조절 (축소/확대 모두 지원)
    work_lines_by_face: Dict[str, List[str]] = {
        fn: _build_face_work_lines(fn) for fn in ["TOP", "FRONT", "BOTTOM", "LEFT", "RIGHT", "BACK"]
    }
    tpl_scale = max(0.35, min(3.0, max((2.0 * W + 2.0 * D) / 380.0, (H + 2.0 * D) / 260.0))) if use_tpl else 1.0
    sc_ui = 1.0
    work_txt_h = 7.0
    note_txt_h = 4.0
    box_pad_x = 14.0
    box_pad_y = 12.0
    front_box_w = 0.0
    front_box_h = 0.0
    gap = 92.0
    gap_top = 92.0
    gap_bot = 92.0
    left_dim_m = 46.0
    left_box_overhang = 0.0
    views_total_w = 0.0
    views_total_h = 0.0

    n_iters = 3 if use_tpl else 1
    for _ in range(n_iters):
        sc_ui = tpl_scale if tpl_scale < 1.0 else min(1.25, 1.0 + (tpl_scale - 1.0) * 0.30)
        sc_ui = max(0.40, sc_ui)
        work_txt_h = round(max(2.6, min(9.0, 7.0 * sc_ui)), 1)
        note_txt_h = round(max(2.0, min(5.5, 4.0 * sc_ui)), 1)
        box_pad_x = round(14.0 * sc_ui, 1)
        box_pad_y = round(12.0 * sc_ui, 1)

        front_txt_w, front_txt_h = _measure_mtext_mm(work_lines_by_face["FRONT"], h_mm=work_txt_h)
        front_box_w = max(85.0 * sc_ui, front_txt_w + 2.0 * box_pad_x) if front_txt_w > 0 else 0.0
        front_box_h = max(24.0 * sc_ui, front_txt_h + 2.0 * box_pad_y) if front_txt_h > 0 else 0.0
        top_txt_w, _ = _measure_mtext_mm(work_lines_by_face["TOP"], h_mm=work_txt_h)
        bot_txt_w, _ = _measure_mtext_mm(work_lines_by_face["BOTTOM"], h_mm=work_txt_h)
        _, left_txt_h = _measure_mtext_mm(work_lines_by_face["LEFT"], h_mm=work_txt_h)
        _, right_txt_h = _measure_mtext_mm(work_lines_by_face["RIGHT"], h_mm=work_txt_h)
        _, back_txt_h = _measure_mtext_mm(work_lines_by_face["BACK"], h_mm=work_txt_h)

        gap = round(max(46.0 * sc_ui + 12.0, 0.38 * max(W, H, D)), 1)
        gap_top = max(gap, front_box_h + 34.0 * sc_ui if front_box_h > 0 else gap)
        gap_bot = max(gap, max(left_txt_h, right_txt_h, back_txt_h) + 42.0 * sc_ui)
        left_dim_m = round(38.0 * sc_ui, 1)
        left_box_overhang = max(0.0, (front_box_w + 24.0 * sc_ui) - (D + gap)) if front_box_w > 0 else 0.0
        core_w = D + gap + W + gap + D + gap + W + 36.0 * sc_ui
        right_work_over = max(0.0, (max(top_txt_w, bot_txt_w) + 40.0 * sc_ui) - (gap + D + gap + W + 36.0 * sc_ui))
        views_total_w = left_dim_m + left_box_overhang + core_w + right_work_over
        views_total_h = 26.0 * sc_ui + D + gap_bot + H + gap_top + D + 34.0 * sc_ui

        if use_tpl:
            avail_w = (TPL_INNER["x1"] - TPL_INNER["x0"]) - 36.0
            avail_h = (TPL_INNER["y1"] - TPL_INNER["y0"]) - 36.0
            req_sc_w = views_total_w / (avail_w * 0.90)
            req_sc_h = views_total_h / (avail_h * 0.90)
            # 우하단 표제란 상단과 RIGHT/BACK 하단 작업지시서 회피를 위한 최소 스케일 여유 반영
            need_tb_h = (max(right_txt_h, back_txt_h) + 18.0 * sc_ui) - (D + gap_bot)
            req_sc_tb = (views_total_h + need_tb_h) / (avail_h * 0.90) if need_tb_h > 0 else 0.0
            tpl_scale = round(max(0.35, min(3.5, max(req_sc_w, req_sc_h, req_sc_tb))), 3)

    if use_tpl:
        doc.header["$LTSCALE"] = round(max(3.0, 10.0 * sc_ui), 1)
        if abs(tpl_scale - 1.0) > 0.001:
            ax, ay = TPL_SHEET["x0"], TPL_SHEET["y0"]
            for e in list(msp):
                if e.dxftype() == "INSERT" and e.dxf.name.upper() == "LAYOUT":
                    e.dxf.insert = (ax + (e.dxf.insert.x - ax) * tpl_scale, ay + (e.dxf.insert.y - ay) * tpl_scale, 0.0)
                    e.dxf.xscale *= tpl_scale
                    e.dxf.yscale *= tpl_scale
                elif e.dxftype() in ("TEXT", "MTEXT"):
                    e.dxf.insert = (ax + (e.dxf.insert.x - ax) * tpl_scale, ay + (e.dxf.insert.y - ay) * tpl_scale, 0.0)
                    if e.dxftype() == "TEXT":
                        e.dxf.height *= tpl_scale
                    else:
                        e.dxf.char_height *= tpl_scale

        def sx(x: float) -> float:
            return TPL_SHEET["x0"] + (x - TPL_SHEET["x0"]) * tpl_scale

        def sy(y: float) -> float:
            return TPL_SHEET["y0"] + (y - TPL_SHEET["y0"]) * tpl_scale

        in_pad_x = 18.0 * min(1.0, tpl_scale)
        in_pad_y = 18.0 * min(1.0, tpl_scale)
        in_x0, in_x1 = sx(TPL_INNER["x0"]) + in_pad_x, sx(TPL_INNER["x1"]) - in_pad_x
        in_y0, in_y1 = sy(TPL_INNER["y0"]) + in_pad_y, sy(TPL_INNER["y1"]) - in_pad_y
        slack_x = max(0.0, (in_x1 - in_x0) - views_total_w)
        slack_y = max(0.0, (in_y1 - in_y0) - views_total_h)
        ox_left = round(in_x0 + left_dim_m + left_box_overhang + slack_x * 0.45, 1)
        # BACK 하단 지시서가 우하단 표제란과 겹치지 않도록 하단 기준선 확보
        oy_bot = round(in_y0 + 24.0 * sc_ui + slack_y * 0.45, 1)
        sheet_name = "LIMSCO-41088"
    else:
        margin = 30.0
        sheet_w = max(841.0, views_total_w + 160.0)
        sheet_h = max(594.0, views_total_h + 150.0)
        ox_left = round(margin + left_dim_m + left_box_overhang + 20.0, 1)
        oy_bot = round(margin + 60.0, 1)
        sheet_name = "CUSTOM"

    # 각 뷰 좌하단 기준 좌표
    pos: Dict[str, Tuple[float, float]] = {}
    pos["LEFT"]   = (ox_left,                                 oy_bot + D + gap_bot)
    pos["FRONT"]  = (ox_left + D + gap,                       oy_bot + D + gap_bot)
    pos["RIGHT"]  = (ox_left + D + gap + W + gap,             oy_bot + D + gap_bot)
    pos["BACK"]   = (ox_left + D + gap + W + gap + D + gap,   oy_bot + D + gap_bot)
    pos["TOP"]    = (ox_left + D + gap,                       oy_bot + D + gap_bot + H + gap_top)
    pos["BOTTOM"] = (ox_left + D + gap,                       oy_bot)

    def _fmt_ord(v: float) -> str:
        s = f"{abs(v):.2f}".rstrip("0").rstrip(".")
        return "0" if (not s or s == "-0") else s

    def _ord_text_span(txt_s: str, dim_h: float, is_x: bool) -> float:
        """누진치수 문자 실폭(mm) 정밀 추정 (맑은 고딕 숫자/소수점 기준)."""
        if not is_x:
            return 1.22 * dim_h
        w = sum((0.26 if ch == "." else 0.56) * dim_h for ch in txt_s)
        return w + 0.30 * dim_h

    def _pack_ord_coords(
        items: List[Tuple[float, float, float]],  # (feat_coord, other_coord, meas_val)
        is_x: bool,
        dim_h: float = 6.5,
        fixed_origin_val: float = 0.0,
        span_max: Optional[float] = None,
    ) -> List[Tuple[float, float, float, float]]:
        """영점(0)은 무조건 일자(꺾임 0). 최대한 밀착 배치 + 2패스 국소 완화로 끝점 꺾임 최소화.
        반환: [(feat_coord, other_coord, txt_coord, meas_val), ...]
        """
        if not items:
            return []
        ordered = sorted(items, key=lambda t: -t[0])
        gap = 0.20 * dim_h
        spans = [_ord_text_span(_fmt_ord(meas), dim_h, is_x) for _, _, meas in ordered]
        halfs = [sp * 0.5 for sp in spans]
        feats = [t[0] for t in ordered]
        oths = [t[1] for t in ordered]
        meass = [t[2] for t in ordered]
        txts = list(feats)

        # 1패스: 영점(0) 고정 → 먼 방향(좌측/하측)으로 진행하며 안 겹치면 일자, 겹칠 때만 최소 밀착 이동
        prev_lo = 1e18
        for i in range(len(ordered)):
            if abs(meass[i] - fixed_origin_val) < 0.05:
                txts[i] = feats[i]
            elif feats[i] + halfs[i] <= prev_lo - gap:
                txts[i] = feats[i]
            else:
                txts[i] = (prev_lo - gap) - halfs[i]
            prev_lo = txts[i] - halfs[i]

        # 2패스: 영점(0)과 끝점(span_max)을 우선 보호하며 우측/상측 빈 공간 범위 내 국소 탄성 완화
        origin_idx = next((i for i, m in enumerate(meass) if abs(m - fixed_origin_val) < 0.05), None)
        end_idx = next((i for i, m in enumerate(meass) if span_max is not None and abs(m - span_max) < 0.05), None)
        if end_idx is not None and txts[end_idx] < feats[end_idx] - 0.05:
            # 끝점 치수가 외곽선 밖으로 밀렸으면 우측으로 최대한 되당김(영점 고정!)
            txts[end_idx] = feats[end_idx]
            for i in range(end_idx - 1, -1, -1):
                if i == origin_idx:
                    continue
                min_pos = txts[i + 1] + halfs[i + 1] + gap + halfs[i]
                if txts[i] < min_pos:
                    txts[i] = min_pos
            # 영점과 충돌하면 다시 영점 고정 후 좌측으로 밀어 최소 이동 보장
            if origin_idx is not None and origin_idx < len(ordered) - 1:
                txts[origin_idx] = feats[origin_idx]
                for i in range(origin_idx + 1, len(ordered)):
                    max_pos = txts[i - 1] - halfs[i - 1] - gap - halfs[i]
                    if txts[i] > max_pos:
                        txts[i] = max_pos

        return [(feats[i], oths[i], txts[i], meass[i]) for i in range(len(ordered))]

    bot_x_offset_by_view: Dict[str, float] = {fn: 0.0 for fn in ["TOP", "FRONT", "BOTTOM", "LEFT", "RIGHT", "BACK"]}
    view_dim_queue: List[Tuple] = []

    skipped_opp = 0
    n_ord_dims = 0
    n_eng_drawn = 0
    n_cone_drawn = 0

    # 6면 외형선 (3D STEP B-Rep 실엣지 직접 투영) + 직교/경사 내부 은선 + 각인 + 우상단 (0,0) 누진치수
    def _depth_from_view(pt_uvw: np.ndarray, fn: str) -> float:
        if fn == "FRONT":  return float(pt_uvw[2])
        if fn == "BACK":   return D - float(pt_uvw[2])
        if fn == "TOP":    return float(pt_uvw[1])
        if fn == "BOTTOM": return H - float(pt_uvw[1])
        if fn == "LEFT":   return float(pt_uvw[0])
        if fn == "RIGHT":  return W - float(pt_uvw[0])
        return 999.0

    def _edge_arc_angles_2d(fn: str, edge: BRepEdge) -> Tuple[float, float, float]:
        p0_2 = project_to_view(fn, edge.p0, dims)
        p1_2 = project_to_view(fn, edge.p1, dims)
        pc_2 = project_to_view(fn, edge.center, dims)
        ccw_2d = (float(np.dot(edge.axis, VIEW_OUT_NORMAL[fn])) > 0.0) == edge.same_sense
        a0 = math.degrees(math.atan2(p0_2[1] - pc_2[1], p0_2[0] - pc_2[0])) % 360.0
        a1 = math.degrees(math.atan2(p1_2[1] - pc_2[1], p1_2[0] - pc_2[0])) % 360.0
        if ccw_2d:
            s_deg, e_deg = a0, a1
        else:
            s_deg, e_deg = a1, a0
        sweep = (e_deg - s_deg) % 360.0
        if sweep < 1e-3 and math.hypot(p0_2[0] - p1_2[0], p0_2[1] - p1_2[1]) < 1e-2:
            sweep = 360.0
        return s_deg, e_deg, sweep

    def _is_visible_from_view(pt_uvw: np.ndarray, r_edge: float, fn: str) -> bool:
        d = _depth_from_view(pt_uvw, fn)
        if d <= 0.08:
            return True
        n_out = VIEW_OUT_NORMAL[fn]
        # (1) 동축 FeatureGroup 탐색 (같은 축 & 2D 중심 근접, 깊이 구간 최인접 우선)
        best_g = None
        best_d_ax = 999.0
        p2_pt = np.array(project_to_view(fn, pt_uvw, dims))
        for g in groups:
            if abs(float(np.dot(g.axis, n_out))) < 0.995:
                continue
            p2_g = np.array(project_to_view(fn, g.anchor, dims))
            if float(np.linalg.norm(p2_pt - p2_g)) > 0.45:
                continue
            d_ax_min = 999.0
            for s in g.segs:
                ds0 = _depth_from_view(s.p0, fn)
                ds1 = _depth_from_view(s.p1, fn)
                lo_s, hi_s = min(ds0, ds1), max(ds0, ds1)
                gap_s = 0.0 if lo_s <= d <= hi_s else min(abs(d - lo_s), abs(d - hi_s))
                d_ax_min = min(d_ax_min, gap_s)
            if d_ax_min < best_d_ax:
                best_d_ax = d_ax_min
                best_g = g
        if best_g is not None and best_d_ax <= 9.5:
            if not (fn in best_g.open_faces or best_g.entry_face == fn):
                return False
            # (2) 좁은 목(언더컷/반대편 카운터보어) 가림 검사
            r_closer_min = 1e9
            for s in best_g.segs:
                ds0 = _depth_from_view(s.p0, fn)
                ds1 = _depth_from_view(s.p1, fn)
                lo_s, hi_s = min(ds0, ds1), max(ds0, ds1)
                if lo_s < d - 0.15:
                    r_closer_min = min(r_closer_min, s.r)
            if r_closer_min < 1e8 and r_edge > r_closer_min + 0.18:
                return False
            return True
        # (3) 비원형/보조 단차: vname 외면에서 시작해 깊이 d 이상 이어지는 원통/원뿔 개구부 내부인지 확인
        for s in cyls:
            if abs(float(np.dot(s.axis, n_out))) < 0.995:
                continue
            ds0 = _depth_from_view(s.p0, fn)
            ds1 = _depth_from_view(s.p1, fn)
            if min(ds0, ds1) <= 0.15 and max(ds0, ds1) >= d - 0.25:
                p2_s = np.array(project_to_view(fn, s.p0, dims))
                if float(np.linalg.norm(p2_pt - p2_s)) <= s.r + 0.35:
                    return True
        for cn in cone_segs:
            if abs(float(np.dot(cn.axis, n_out))) < 0.995:
                continue
            dc0 = _depth_from_view(cn.p0, fn)
            dc1 = _depth_from_view(cn.p1, fn)
            if min(dc0, dc1) <= 0.15 and max(dc0, dc1) >= d - 0.25:
                p2_c = np.array(project_to_view(fn, cn.p0, dims))
                if float(np.linalg.norm(p2_pt - p2_c)) <= max(cn.r0, cn.r1) + 0.35:
                    return True
        return False

    def _merge_arc_intervals(intervals: List[Tuple[float, float]], tol: float = 0.25) -> List[Tuple[float, float]]:
        """[0, 360] 구간 목록을 정렬·병합."""
        segs: List[Tuple[float, float]] = []
        for s, e in intervals:
            if e - s >= 359.5:
                return [(0.0, 360.0)]
            if e < s:
                segs.append((s, 360.0))
                segs.append((0.0, e))
            elif e > s + 1e-3:
                segs.append((s, e))
        if not segs:
            return []
        segs.sort(key=lambda x: x[0])
        merged_iv: List[List[float]] = [[segs[0][0], segs[0][1]]]
        for s, e in segs[1:]:
            if s <= merged_iv[-1][1] + tol:
                merged_iv[-1][1] = max(merged_iv[-1][1], e)
            else:
                merged_iv.append([s, e])
        # 360도 경계 wrap-around 병합
        if len(merged_iv) >= 2 and merged_iv[0][0] <= tol and merged_iv[-1][1] >= 360.0 - tol:
            merged_iv[0][0] = merged_iv[-1][0]
            merged_iv.pop()
        tot = sum((b - a if b >= a else (360.0 - a + b)) for a, b in merged_iv)
        if tot >= 359.5:
            return [(0.0, 360.0)]
        return [(a, b) for a, b in merged_iv]

    def _loop_is_engraving_outline(lp: BRepLoop, fn: str) -> bool:
        if lp.is_outer:
            return False
        if any(e.kind == "CIRCLE" and e.r >= 0.8 for e in lp.edges):
            return False
        pts_2d = []
        for e in lp.edges:
            if e.kind == "BSPLINE" and e.poly_pts:
                pts_2d.extend(project_to_view(fn, p, dims) for p in e.poly_pts)
            else:
                pts_2d.append(project_to_view(fn, e.p0, dims))
                pts_2d.append(project_to_view(fn, e.p1, dims))
        if not pts_2d:
            return False
        xs_l = [p[0] for p in pts_2d]
        ys_l = [p[1] for p in pts_2d]
        lx0, lx1, ly0, ly1 = min(xs_l), max(xs_l), min(ys_l), max(ys_l)
        if max(lx1 - lx0, ly1 - ly0) >= 22.0:
            return False
        for ex0, ey0, ex1, ey1 in eng_2d_boxes_by_view.get(fn, []):
            if lx0 >= ex0 - 0.35 and lx1 <= ex1 + 0.35 and ly0 >= ey0 - 0.35 and ly1 <= ey1 + 0.35:
                return True
        return False

    smart_hidden = _select_smart_hidden_groups(groups, dims) if hidden_mode == "smart" else None

    for vname in ["TOP", "FRONT", "BOTTOM", "LEFT", "RIGHT", "BACK"]:
        vx0, vy0 = pos[vname]
        vw, vh = view_size(vname, dims)
        vn = view_normal_axis(vname)
        n_out = VIEW_OUT_NORMAL[vname]
        opp_face = OPPOSITE_FACE[vname]
        ox_tr, oy_tr = vx0 + vw, vy0 + vh  # 우상단 영점 (0, 0)

        # 41088 도면 기준: 하단 영문 뷰 제목 및 우상단 원형 마커 없음
        drawn_lines = set()
        arc_buckets: Dict[Tuple[str, float, float, float], List[Tuple[float, float]]] = defaultdict(list)
        arc_exact_meta: Dict[Tuple[str, float, float, float], Tuple[float, float, float]] = {}
        vis_hole_centers: List[List[float]] = []  # [exact_cx, exact_cy, max_r]
        collected_ec_ids = set()

        def _is_on_view_border(ax_x: float, ax_y: float, bx_x: float, bx_y: float, tol: float = 0.05) -> bool:
            vx1, vy1 = vx0 + vw, vy0 + vh
            return (
                (abs(ax_x - vx0) <= tol and abs(bx_x - vx0) <= tol)
                or (abs(ax_x - vx1) <= tol and abs(bx_x - vx1) <= tol)
                or (abs(ax_y - vy0) <= tol and abs(bx_y - vy0) <= tol)
                or (abs(ax_y - vy1) <= tol and abs(bx_y - vy1) <= tol)
            )

        def _clip_seg_to_rect(
            ax_x: float, ax_y: float, bx_x: float, bx_y: float,
            rx0: float, ry0: float, rx1: float, ry1: float,
        ) -> Optional[Tuple[float, float, float, float]]:
            dx, dy = bx_x - ax_x, bx_y - ax_y
            t0, t1 = 0.0, 1.0
            for p, q in ((-dx, ax_x - rx0), (dx, rx1 - ax_x), (-dy, ax_y - ry0), (dy, ry1 - ax_y)):
                if abs(p) < 1e-12:
                    if q < -1e-9:
                        return None
                else:
                    t = q / p
                    if p < 0.0:
                        if t > t1:
                            return None
                        if t > t0:
                            t0 = t
                    else:
                        if t < t0:
                            return None
                        if t < t1:
                            t1 = t
            if t1 <= t0 + 1e-9:
                return None
            return (ax_x + t0 * dx, ax_y + t0 * dy, ax_x + t1 * dx, ax_y + t1 * dy)

        def _add_das_clipped(ax_x: float, ax_y: float, bx_x: float, bx_y: float):
            clipped = _clip_seg_to_rect(ax_x, ax_y, bx_x, bx_y, vx0, vy0, vx0 + vw, vy0 + vh)
            if clipped is None:
                return
            cx0, cy0, cx1, cy1 = clipped
            if math.hypot(cx1 - cx0, cy1 - cy0) < 0.02:
                return
            if _is_on_view_border(cx0, cy0, cx1, cy1):
                return
            _add_line_dedup(cx0, cy0, cx1, cy1, "DAS")

        def _clip_arc_intervals_to_rect(
            cx: float, cy: float, r: float,
            ivs: List[Tuple[float, float]],
            rx0: float, ry0: float, rx1: float, ry1: float,
            tol: float = 1e-3,
        ) -> List[Tuple[float, float]]:
            if not ivs or r < 1e-6:
                return ivs
            if (cx - r >= rx0 - tol and cx + r <= rx1 + tol
                    and cy - r >= ry0 - tol and cy + r <= ry1 + tol):
                return ivs
            # 사각형 4변 직선과 원의 교점 각도 수집
            cuts: List[float] = []
            for vx in (rx0, rx1):
                val = (vx - cx) / r
                if abs(val) <= 1.0:
                    ang = math.degrees(math.acos(max(-1.0, min(1.0, val))))
                    cuts.append(ang % 360.0)
                    cuts.append((-ang) % 360.0)
            for vy in (ry0, ry1):
                val = (vy - cy) / r
                if abs(val) <= 1.0:
                    ang = math.degrees(math.asin(max(-1.0, min(1.0, val))))
                    cuts.append(ang % 360.0)
                    cuts.append((180.0 - ang) % 360.0)
            kept: List[Tuple[float, float]] = []
            for s_deg, e_deg in ivs:
                if e_deg - s_deg >= 359.5:
                    s_a, sw = 0.0, 360.0
                else:
                    s_a = s_deg % 360.0
                    sw = (e_deg - s_deg) % 360.0
                    if sw < 1e-3:
                        continue
                rel_cuts = [0.0, sw]
                for c_ang in cuts:
                    rel = (c_ang - s_a) % 360.0
                    if 1e-4 < rel < sw - 1e-4:
                        rel_cuts.append(rel)
                rel_cuts.sort()
                for i in range(len(rel_cuts) - 1):
                    a_rel, b_rel = rel_cuts[i], rel_cuts[i + 1]
                    if b_rel - a_rel < 0.05:
                        continue
                    mid_rad = math.radians(s_a + 0.5 * (a_rel + b_rel))
                    mx = cx + r * math.cos(mid_rad)
                    my = cy + r * math.sin(mid_rad)
                    if (rx0 - tol <= mx <= rx1 + tol) and (ry0 - tol <= my <= ry1 + tol):
                        kept.append(((s_a + a_rel) % 360.0, (s_a + b_rel) % 360.0))
            return _merge_arc_intervals(kept)

        def _add_line_dedup(ax_x: float, ax_y: float, bx_x: float, bx_y: float, lay: str):
            if math.hypot(bx_x - ax_x, bx_y - ax_y) < 0.02:
                return
            ka = (round(ax_x, 2), round(ax_y, 2))
            kb = (round(bx_x, 2), round(bx_y, 2))
            key = (lay, min(ka, kb), max(ka, kb))
            if key in drawn_lines:
                return
            drawn_lines.add(key)
            msp.add_line((ax_x, ax_y), (bx_x, bx_y), dxfattribs={"layer": lay})

        def _add_arc_bucket(lay: str, edge: BRepEdge):
            if edge.center is None or edge.axis is None:
                return
            pc_2 = project_to_view(vname, edge.center, dims)
            cx, cy = vx0 + pc_2[0], vy0 + pc_2[1]
            s_deg, e_deg, sweep = _edge_arc_angles_2d(vname, edge)
            if sweep < 0.05:
                return
            bkey = (lay, round(cx, 2), round(cy, 2), round(edge.r, 2))
            if bkey not in arc_exact_meta:
                arc_exact_meta[bkey] = (cx, cy, edge.r)
            if sweep >= 359.5:
                arc_buckets[bkey].append((0.0, 360.0))
            else:
                arc_buckets[bkey].append((s_deg, e_deg))
            if lay == "외형" and edge.r >= 0.8:
                matched_hc = False
                for hc in vis_hole_centers:
                    if math.hypot(cx - hc[0], cy - hc[1]) <= 0.15:
                        if edge.r > hc[2]:
                            hc[0], hc[1], hc[2] = cx, cy, edge.r
                        matched_hc = True
                        break
                if not matched_hc:
                    vis_hole_centers.append([cx, cy, edge.r])

        def _emit_edge_line_or_bspline(edge: BRepEdge, lay: str):
            if edge.kind == "BSPLINE" and edge.poly_pts and len(edge.poly_pts) >= 2:
                prev = project_to_view(vname, edge.poly_pts[0], dims)
                for pt_b in edge.poly_pts[1:]:
                    cur = project_to_view(vname, pt_b, dims)
                    _add_line_dedup(vx0 + prev[0], vy0 + prev[1], vx0 + cur[0], vy0 + cur[1], lay)
                    prev = cur
            else:
                a2 = project_to_view(vname, edge.p0, dims)
                b2 = project_to_view(vname, edge.p1, dims)
                _add_line_dedup(vx0 + a2[0], vy0 + a2[1], vx0 + b2[0], vy0 + b2[1], lay)

        # ① 가시 PLANE 면 B-Rep 실엣지 투영 (외곽선은 온전한 직사각형 보호, 가공부 중첩부만 내부로 TRIM!)
        outer_plane_faces: List[BRepFace] = []
        for bf in brep_faces:
            if bf.surf_type != "PLANE" or bf.normal is None:
                continue
            if bf.is_engraving_bottom or bf.is_engraving_sidewall:
                continue
            if float(np.dot(bf.normal, n_out)) <= 0.95:
                continue
            d_face = _depth_from_view(0.5 * (bf.bbox_min + bf.bbox_max), vname)
            if d_face <= 0.08:
                outer_plane_faces.append(bf)

        has_outer_plane = bool(outer_plane_faces)
        use_clean_outer_rect = False
        if has_outer_plane:
            ox_min, oy_min, ox_max, oy_max = 1e18, 1e18, -1e18, -1e18
            for bf in outer_plane_faces:
                c0 = project_to_view(vname, bf.bbox_min, dims)
                c1 = project_to_view(vname, bf.bbox_max, dims)
                ox_min = min(ox_min, c0[0], c1[0])
                oy_min = min(oy_min, c0[1], c1[1])
                ox_max = max(ox_max, c0[0], c1[0])
                oy_max = max(oy_max, c0[1], c1[1])
            if (
                ox_min <= 0.5 and oy_min <= 0.5
                and ox_max >= vw - 0.5 and oy_max >= vh - 0.5
            ):
                use_clean_outer_rect = True
                _add_line_dedup(vx0, vy0, vx0 + vw, vy0, "외형")
                _add_line_dedup(vx0 + vw, vy0, vx0 + vw, vy0 + vh, "외형")
                _add_line_dedup(vx0 + vw, vy0 + vh, vx0, vy0 + vh, "외형")
                _add_line_dedup(vx0, vy0 + vh, vx0, vy0, "외형")

        for bf in brep_faces:
            if bf.surf_type != "PLANE" or bf.normal is None:
                continue
            if bf.is_engraving_bottom or bf.is_engraving_sidewall:
                continue
            if float(np.dot(bf.normal, n_out)) <= 0.95:
                continue
            d_face = _depth_from_view(0.5 * (bf.bbox_min + bf.bbox_max), vname)
            is_outer_face = (d_face <= 0.08)
            for lp in bf.loops:
                if is_outer_face and _loop_is_engraving_outline(lp, vname):
                    continue
                for edge in lp.edges:
                    if edge.kind == "CIRCLE" and edge.center is not None and edge.axis is not None:
                        if abs(float(np.dot(edge.axis, n_out))) < 0.99:
                            continue
                        if is_outer_face or _is_visible_from_view(edge.center, edge.r, vname):
                            collected_ec_ids.add(edge.ec_id)
                            _add_arc_bucket("외형", edge)
                    else:
                        if use_clean_outer_rect and is_outer_face and lp.is_outer:
                            collected_ec_ids.add(edge.ec_id)
                            continue
                        mid_e = 0.5 * (edge.p0 + edge.p1)
                        if is_outer_face or _is_visible_from_view(mid_e, 0.0, vname):
                            if use_clean_outer_rect and (not is_outer_face) and edge.kind == "LINE":
                                a2 = project_to_view(vname, edge.p0, dims)
                                b2 = project_to_view(vname, edge.p1, dims)
                                if _is_on_view_border(vx0 + a2[0], vy0 + a2[1], vx0 + b2[0], vy0 + b2[1]):
                                    collected_ec_ids.add(edge.ec_id)
                                    continue
                            collected_ec_ids.add(edge.ec_id)
                            _emit_edge_line_or_bspline(edge, "외형")

        # 외곽 PLANE이 없는 비정형 솔리드만 고정 사각형 폴백
        if not has_outer_plane:
            msp.add_lwpolyline(
                [(vx0, vy0), (vx0 + vw, vy0), (vx0 + vw, vy0 + vh), (vx0, vy0 + vh)],
                close=True,
                dxfattribs={"layer": "외형"},
            )

        # ② 비평면(원뿔/토러스/원통) 축방향 CIRCLE/ARC 엣지 투영 (챔퍼 림, 카트리지 시트 경계 등 누락 0건!)
        for bf in brep_faces:
            if bf.surf_type not in ("CONICAL_SURFACE", "TOROIDAL_SURFACE", "CYLINDRICAL_SURFACE"):
                continue
            if bf.is_engraving_bottom or bf.is_engraving_sidewall:
                continue
            for lp in bf.loops:
                for edge in lp.edges:
                    if edge.ec_id in collected_ec_ids:
                        continue
                    if edge.kind != "CIRCLE" or edge.center is None or edge.axis is None:
                        continue
                    if edge.r < 0.45:
                        continue
                    if abs(float(np.dot(edge.axis, n_out))) < 0.99:
                        continue
                    if _is_visible_from_view(edge.center, edge.r, vname):
                        collected_ec_ids.add(edge.ec_id)
                        _add_arc_bucket("외형", edge)
                    elif not hide_opposite:
                        collected_ec_ids.add(edge.ec_id)
                        _add_arc_bucket("DAS", edge)
                    else:
                        skipped_opp += 1

        # ③ 원호 구간 병합 후 외곽선 내부로 안전 TRIM하여 일괄 출력 (360° -> CIRCLE, 부분 절단 -> 정확한 ARC!)
        for bkey, ivs in arc_buckets.items():
            lay = bkey[0]
            cx, cy, r = arc_exact_meta[bkey]
            merged_ivs = _merge_arc_intervals(ivs)
            if use_clean_outer_rect:
                merged_ivs = _clip_arc_intervals_to_rect(cx, cy, r, merged_ivs, vx0, vy0, vx0 + vw, vy0 + vh)
            for s_deg, e_deg in merged_ivs:
                if e_deg - s_deg >= 359.5:
                    msp.add_circle((cx, cy), r, dxfattribs={"layer": lay})
                else:
                    msp.add_arc((cx, cy), r, s_deg, e_deg, dxfattribs={"layer": lay})
                n_cone_drawn += 1

        # ④ 가시 홀 중심선 (중심당 1회, 최대 가시 반경의 정확한 실수 좌표 기준)
        for cx, cy, max_r in vis_hole_centers:
            ext = max_r + 3.0
            msp.add_line((cx - ext, cy), (cx + ext, cy), dxfattribs={"layer": "CEN"})
            msp.add_line((cx, cy - ext), (cx, cy + ext), dxfattribs={"layer": "CEN"})

        # ⑤ 직교/경사 내부 유로 은선(DAS: 외곽선 내부 TRIM 및 중복 제거) 및 그룹 통합 중심선(CEN)
        if smart_hidden is not None:
            for g in groups:
                if abs(float(np.dot(g.axis, vn))) > 0.99:
                    continue
                if id(g) not in smart_hidden[vname]:
                    skipped_opp += 1
                    continue
                if not g.segs:
                    continue
                # 선별된 캐비티/포트는 0.5mm 진입 카운터보어 등 미세 단차까지 100% 연속 작도!
                kept_segs = list(g.segs)
                ref_seg = max(kept_segs, key=lambda s: s.length)
                p_ref2 = np.array(project_to_view(vname, ref_seg.p0, dims))
                q_ref2 = np.array(project_to_view(vname, ref_seg.p1, dims))
                ax_ref = q_ref2 - p_ref2
                al_ref = float(np.linalg.norm(ax_ref))
                if al_ref < 0.1:
                    continue
                u_ref = ax_ref / al_ref
                n_ref = np.array([-u_ref[1], u_ref[0]])
                step_pts: List[Tuple[float, float]] = []
                for s in kept_segs:
                    a2 = np.array(project_to_view(vname, s.p0, dims))
                    b2 = np.array(project_to_view(vname, s.p1, dims))
                    d2 = b2 - a2
                    l2 = float(np.linalg.norm(d2))
                    if l2 < 0.05:
                        continue
                    u2 = d2 / l2
                    n2 = np.array([-u2[1], u2[0]])
                    for sgn in (-1.0, 1.0):
                        pa = a2 + sgn * s.r * n2
                        pb = b2 + sgn * s.r * n2
                        _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])
                    step_pts.append((float(np.dot(a2 - p_ref2, u_ref)), s.r))
                    step_pts.append((float(np.dot(b2 - p_ref2, u_ref)), s.r))
                # 동일 그룹 소속 원뿔(테이퍼·챔퍼·드릴날끝) 끝점도 단차 병합 목록에 합산해 빈틈/중복가로선 동시 제거
                for cn in cone_segs:
                    if cone_to_group.get(id(cn)) is not g:
                        continue
                    if abs(float(np.dot(cn.axis, vn))) > 0.99:
                        continue
                    ca2 = np.array(project_to_view(vname, cn.p0, dims))
                    cb2 = np.array(project_to_view(vname, cn.p1, dims))
                    if float(np.linalg.norm(cb2 - ca2)) < 0.15:
                        continue
                    if cn.r0 >= 0.35:
                        step_pts.append((float(np.dot(ca2 - p_ref2, u_ref)), cn.r0))
                    if cn.r1 >= 0.35:
                        step_pts.append((float(np.dot(cb2 - p_ref2, u_ref)), cn.r1))
                # 동축 단차 경계 중복 가로선 1개로 통합
                step_pts.sort(key=lambda x: x[0])
                merged_steps: List[List[float]] = []  # [t_sum, count, max_r]
                for t_val, r_val in step_pts:
                    if merged_steps and abs(t_val - merged_steps[-1][0] / merged_steps[-1][1]) <= 0.15:
                        merged_steps[-1][0] += t_val
                        merged_steps[-1][1] += 1.0
                        if r_val > merged_steps[-1][2]:
                            merged_steps[-1][2] = r_val
                    else:
                        merged_steps.append([t_val, 1.0, r_val])
                for t_sum, cnt_s, max_r in merged_steps:
                    pt_s = p_ref2 + (t_sum / cnt_s) * u_ref
                    _add_das_clipped(vx0 + pt_s[0] - max_r * n_ref[0], vy0 + pt_s[1] - max_r * n_ref[1],
                                     vx0 + pt_s[0] + max_r * n_ref[0], vy0 + pt_s[1] + max_r * n_ref[1])
                # 118° 드릴 날끝 보완 (교차 유로에 의해 STEP에서 날끝 원뿔이 절단된 블라인드 홀)
                st_tip = synth_tip_by_gid.get(id(g))
                if st_tip is not None:
                    p_mx3, p_sh3, p_tp3, r_c = st_tip
                    mx2 = np.array(project_to_view(vname, p_mx3, dims))
                    sh2 = np.array(project_to_view(vname, p_sh3, dims))
                    tp2 = np.array(project_to_view(vname, p_tp3, dims))
                    vt = tp2 - sh2
                    lt = float(np.linalg.norm(vt))
                    if lt > 0.2:
                        ut = vt / lt
                        nt = np.array([-ut[1], ut[0]])
                        # PRT 깊이가 STEP보다 더 깊으면 코어 원통 은선도 어깨(sh2)까지 연장
                        if float(np.dot(sh2 - mx2, ut)) > 0.3:
                            for sgn in (-1.0, 1.0):
                                pa = mx2 + sgn * r_c * nt
                                pb = sh2 + sgn * r_c * nt
                                _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])
                            _add_das_clipped(vx0 + sh2[0] - r_c * nt[0], vy0 + sh2[1] - r_c * nt[1],
                                             vx0 + sh2[0] + r_c * nt[0], vy0 + sh2[1] + r_c * nt[1])
                        for sgn in (-1.0, 1.0):
                            pa = sh2 + sgn * r_c * nt
                            _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + tp2[0], vy0 + tp2[1])
        else:
            for c in cyls:
                g_own = cyl_to_group.get(id(c))
                dot_n = abs(float(np.dot(c.axis, vn)))
                if dot_n <= 0.99:
                    if hide_opposite and g_own is not None and (not g_own.thru) and g_own.entry_face == opp_face:
                        skipped_opp += 1
                        continue
                    a2 = np.array(project_to_view(vname, c.p0, dims))
                    b2 = np.array(project_to_view(vname, c.p1, dims))
                    d2 = b2 - a2
                    l2 = float(np.linalg.norm(d2))
                    if l2 < 0.1:
                        continue
                    u2 = d2 / l2
                    n2 = np.array([-u2[1], u2[0]])

                    for sgn in (-1.0, 1.0):
                        pa = a2 + sgn * c.r * n2
                        pb = b2 + sgn * c.r * n2
                        _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])
                    _add_das_clipped(vx0 + a2[0] - c.r * n2[0], vy0 + a2[1] - c.r * n2[1],
                                     vx0 + a2[0] + c.r * n2[0], vy0 + a2[1] + c.r * n2[1])
                    _add_das_clipped(vx0 + b2[0] - c.r * n2[0], vy0 + b2[1] - c.r * n2[1],
                                     vx0 + b2[0] + c.r * n2[0], vy0 + b2[1] + c.r * n2[1])
                    if not cone_segs:
                        for tip in c.cones:
                            t2 = np.array(project_to_view(vname, tip, dims))
                            da = float(np.linalg.norm(t2 - a2))
                            db = float(np.linalg.norm(t2 - b2))
                            base2 = a2 if da < db else b2
                            if float(np.linalg.norm(t2 - base2)) > 0.4:
                                _add_das_clipped(vx0 + base2[0] - c.r * n2[0], vy0 + base2[1] - c.r * n2[1],
                                                 vx0 + t2[0], vy0 + t2[1])
                                _add_das_clipped(vx0 + base2[0] + c.r * n2[0], vy0 + base2[1] + c.r * n2[1],
                                                 vx0 + t2[0], vy0 + t2[1])

        # 동축 FeatureGroup 단위로 통합 중심선(CEN) 1줄 작도
        for g in groups:
            if abs(float(np.dot(g.axis, vn))) > 0.99:
                continue
            if smart_hidden is not None:
                if id(g) not in smart_hidden[vname]:
                    continue
            elif hide_opposite and (not g.thru) and g.entry_face == opp_face:
                continue
            if not g.segs:
                continue
            p_ref2 = np.array(project_to_view(vname, g.segs[0].p0, dims))
            q_ref2 = np.array(project_to_view(vname, g.segs[0].p1, dims))
            ax2 = q_ref2 - p_ref2
            al2 = float(np.linalg.norm(ax2))
            if al2 < 1e-4:
                continue
            u2 = ax2 / al2
            t_min, t_max = 1e18, -1e18
            for s in g.segs:
                sa2 = np.array(project_to_view(vname, s.p0, dims))
                sb2 = np.array(project_to_view(vname, s.p1, dims))
                ta = float(np.dot(sa2 - p_ref2, u2))
                tb = float(np.dot(sb2 - p_ref2, u2))
                t_min = min(t_min, ta, tb)
                t_max = max(t_max, ta, tb)
            st_tip_c = synth_tip_by_gid.get(id(g))
            if st_tip_c is not None:
                tp2_c = np.array(project_to_view(vname, st_tip_c[2], dims))
                tt_c = float(np.dot(tp2_c - p_ref2, u2))
                t_min = min(t_min, tt_c)
                t_max = max(t_max, tt_c)
            if t_max - t_min < 0.1:
                continue
            ca = p_ref2 + (t_min - 3.0) * u2
            cb = p_ref2 + (t_max + 3.0) * u2
            _add_line_dedup(vx0 + ca[0], vy0 + ca[1], vx0 + cb[0], vy0 + cb[1], "CEN")

        for cn in cone_segs:
            g_own = cone_to_group.get(id(cn))
            dot_n = abs(float(np.dot(cn.axis, vn)))
            if dot_n <= 0.99:
                if smart_hidden is not None:
                    if g_own is None or id(g_own) not in smart_hidden[vname]:
                        skipped_opp += 1
                        continue
                    a2 = np.array(project_to_view(vname, cn.p0, dims))
                    b2 = np.array(project_to_view(vname, cn.p1, dims))
                    d2 = b2 - a2
                    l2 = float(np.linalg.norm(d2))
                    if l2 < 0.15:
                        continue
                    u2 = d2 / l2
                    n2 = np.array([-u2[1], u2[0]])
                    for sgn in (-1.0, 1.0):
                        pa = a2 + sgn * cn.r0 * n2
                        pb = b2 + sgn * cn.r1 * n2
                        _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])
                    n_cone_drawn += 1
                    continue
                if hide_opposite and g_own is not None and (not g_own.thru) and g_own.entry_face == opp_face:
                    skipped_opp += 1
                    continue
                a2 = np.array(project_to_view(vname, cn.p0, dims))
                b2 = np.array(project_to_view(vname, cn.p1, dims))
                d2 = b2 - a2
                l2 = float(np.linalg.norm(d2))
                if l2 < 0.35:
                    continue
                u2 = d2 / l2
                n2 = np.array([-u2[1], u2[0]])
                for sgn in (-1.0, 1.0):
                    pa = a2 + sgn * cn.r0 * n2
                    pb = b2 + sgn * cn.r1 * n2
                    _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])
                if cn.r0 >= 0.4:
                    _add_das_clipped(vx0 + a2[0] - cn.r0 * n2[0], vy0 + a2[1] - cn.r0 * n2[1],
                                     vx0 + a2[0] + cn.r0 * n2[0], vy0 + a2[1] + cn.r0 * n2[1])
                if cn.r1 >= 0.4:
                    _add_das_clipped(vx0 + b2[0] - cn.r1 * n2[0], vy0 + b2[1] - cn.r1 * n2[1],
                                     vx0 + b2[0] + cn.r1 * n2[0], vy0 + b2[1] + cn.r1 * n2[1])
                n_cone_drawn += 1

        for tr in torus_segs:
            g_own = torus_to_group.get(id(tr))
            dot_n = abs(float(np.dot(tr.axis, vn)))
            if dot_n <= 0.99:
                if smart_hidden is not None:
                    if g_own is None or (not g_own.is_cavity) or id(g_own) not in smart_hidden[vname]:
                        continue
                elif hide_opposite and g_own is not None and (not g_own.thru) and g_own.entry_face == opp_face:
                    continue
                a2 = np.array(project_to_view(vname, tr.center + tr.t0 * tr.axis, dims))
                b2 = np.array(project_to_view(vname, tr.center + tr.t1 * tr.axis, dims))
                d2 = b2 - a2
                l2 = float(np.linalg.norm(d2))
                if l2 < 0.35:
                    continue
                u2 = d2 / l2
                n2 = np.array([-u2[1], u2[0]])
                for sgn in (-1.0, 1.0):
                    pa = a2 + sgn * tr.r_max * n2
                    pb = b2 + sgn * tr.r_max * n2
                    _add_das_clipped(vx0 + pa[0], vy0 + pa[1], vx0 + pb[0], vy0 + pb[1])

        # ⑥ 각인 선분 투영 (전용 레이어 '각인', 노랑 실선)
        for eg in engravings:
            if eg.face != vname:
                continue
            a2 = project_to_view(vname, eg.p0, dims)
            b2 = project_to_view(vname, eg.p1, dims)
            msp.add_line((vx0 + a2[0], vy0 + a2[1]), (vx0 + b2[0], vy0 + b2[1]), dxfattribs={"layer": "각인"})
            n_eng_drawn += 1

        # ⑥-2 Creo 3D 주석(#Notes) 원위치 그대로 투영 (노랑 MTEXT, note_txt_h 비례)
        for pn in projected_annot_notes:
            if pn.get("face") != vname:
                continue
            px_n, py_n = pn["xy"]
            mt_n = msp.add_mtext(
                pn["text"],
                dxfattribs={"layer": "주서", "color": 2, "char_height": note_txt_h, "style": "Standard"},
            )
            mt_n.set_location((vx0 + px_n, vy0 + py_n), attachment_point=7)  # BOTTOM_LEFT

        # 7) 해당 면에 개방된 모든 피처 그룹 — 3D 미표기 포트(M1..)/캐비티만 노랑 MTEXT(note_txt_h) 표기!
        view_groups = [
            g for g in groups
            if (vname in g.open_faces)
            or (g.entry_face == vname)
            or (vname == "BOTTOM" and g.bottom_oring)
        ]
        placed_tags: List[Tuple[float, float]] = []
        for g in view_groups:
            if g.entry_face == "INTERNAL":
                continue
            # HOLE / TAP 가공은 뷰 위 노랑 주석 없이 지시선에 관경 또는 TAP 치수만 기입
            if g.is_mounting and g.mount_kind in ("HOLE", "TAP"):
                continue
            # 3D 음각 각인이 해당 면(vname)에 직접 있으면 중복 라벨 생략
            if (vname, id(g)) in engraved_on_face:
                continue
            # PRT 3D 주석(#Notes)이 해당 면(vname)에 이미 원위치 투영됐으면 중복 라벨 생략
            if (vname, id(g)) in annotated_on_face:
                continue
            # 반대면 단순 관통 출구(반대면 가공·오링홈·주석 없음)는 중복 라벨 생략
            if g.entry_face != vname and (vname, id(g)) not in opp_machined_on_face and not (vname == "BOTTOM" and g.bottom_oring):
                continue
            lbl = _group_port_label(vname, g)
            p_2d = project_to_view(vname, g.anchor, dims)
            max_r = max((s.r for s in g.segs), default=5.0)
            tx = vx0 + p_2d[0] + min(max_r + 1.8 * sc_ui, 8.5 * sc_ui)
            ty = vy0 + p_2d[1] + 2.0 * sc_ui
            for _ in range(8):
                if all(math.hypot(tx - px, ty - py) > 2.4 * note_txt_h for px, py in placed_tags):
                    break
                ty -= 1.4 * note_txt_h
            placed_tags.append((tx, ty))
            mt = msp.add_mtext(lbl, dxfattribs={"layer": "주서", "color": 2, "char_height": note_txt_h, "style": "Standard"})
            mt.set_location((tx, ty), attachment_point=4)  # MIDDLE_LEFT

        # 8) 우상단 (0, 0) 영점 기준 누진치수
        #    - 영점(0): 무조건 일자(꺾임 0)
        #    - 이어지는 치수: 겹치지 않으면 일자, 겹칠 때만 영점 반대 방향으로 최소 밀착 꺾임
        #    - 가공이 많으면(축당 > 7개): 투상도 중심을 기점으로 반대편(X->하단, Y->좌측) 분할 (영점은 무조건 우상단!)
        x_buckets: Dict[int, Tuple[float, float]] = {}  # round(dx,1) -> (fx, fy_src)
        y_buckets: Dict[int, Tuple[float, float]] = {}  # round(dy,1) -> (fx_src, fy)
        x_buckets[0] = (ox_tr, oy_tr)
        x_buckets[int(round(vw * 10))] = (vx0, oy_tr)
        y_buckets[0] = (ox_tr, oy_tr)
        y_buckets[int(round(vh * 10))] = (ox_tr, vy0)

        def _register_ord(fx: float, fy: float):
            dx = max(0.0, min(vw, ox_tr - fx))
            dy = max(0.0, min(vh, oy_tr - fy))
            kx = next((k for k in x_buckets if abs(k / 10.0 - dx) <= 0.05), None)
            if kx is None:
                x_buckets[int(round(dx * 10))] = (fx, fy)
            else:
                # 같은 X에 여러 홀이 있으면 상반부 우선(가장 가까운 외측 면까지 보조선 연장!)
                if fy > x_buckets[kx][1]:
                    x_buckets[kx] = (x_buckets[kx][0], fy)
            ky = next((k for k in y_buckets if abs(k / 10.0 - dy) <= 0.05), None)
            if ky is None:
                y_buckets[int(round(dy * 10))] = (fx, fy)
            else:
                if fx > y_buckets[ky][0]:
                    y_buckets[ky] = (fx, y_buckets[ky][1])

        for g in view_groups:
            if g.entry_face == "INTERNAL":
                continue
            px, py = project_to_view(vname, g.anchor, dims)
            _register_ord(vx0 + px, vy0 + py)
        for cx, cy, _ in vis_hole_centers:
            _register_ord(cx, cy)

        view_dim_queue.append((vname, vx0, vy0, vw, vh, ox_tr, oy_tr, x_buckets, y_buckets, list(vis_hole_centers)))

    # =========================================================================
    # 2단계: 도면 전체 동일 크기의 누진치수 글자 높이 자동 결정 후 6뷰 일괄 작도
    # =========================================================================
    max_dim_h = round(max(2.5, min(7.5, 6.5 * sc_ui)), 1)
    min_dim_h = round(max(2.0, 3.0 * sc_ui), 1)
    _base_cands = [max_dim_h] + [8.0, 7.0, 6.5, 5.5, 5.0, 4.5, 4.0, 3.5, 3.0, 2.5, 2.0]
    dim_h_cands = sorted(set(h for h in _base_cands if min_dim_h <= h <= max_dim_h), reverse=True)
    if not dim_h_cands:
        dim_h_cands = [min_dim_h]

    def _eval_dim_h(cand_h: float) -> Tuple[int, int, float]:
        end_ovf = 0
        max_axis_jogs = 0
        max_jog = 0.0
        for _, vx0_q, vy0_q, vw_q, vh_q, ox_q, oy_q, xb_q, yb_q, _ in view_dim_queue:
            x_items = [(fx, fy, ox_q - fx) for fx, fy in xb_q.values()]
            px = _pack_ord_coords(x_items, is_x=True, dim_h=cand_h, span_max=vw_q)
            jx = [abs(tc - fc) for fc, _, tc, _ in px if abs(tc - fc) > 0.3]
            if len(jx) >= 4 or max(jx, default=0.0) >= 2.2 * cand_h:
                mid_y = vy0_q + vh_q * 0.5
                x_top = [it for it in x_items if abs(it[2]) < 0.05 or abs(it[2] - vw_q) < 0.05 or it[1] >= mid_y - 0.1]
                x_bot = [it for it in x_items if it not in x_top]
                px = (
                    _pack_ord_coords(x_top, is_x=True, dim_h=cand_h, span_max=vw_q)
                    + _pack_ord_coords(x_bot, is_x=True, dim_h=cand_h, span_max=vw_q)
                )
                jx = [abs(tc - fc) for fc, _, tc, _ in px if abs(tc - fc) > 0.3]
            for fc, _, tc, m in px:
                if abs(m - vw_q) < 0.05 and abs(tc - fc) > 0.3:
                    end_ovf += 1
            max_axis_jogs = max(max_axis_jogs, len(jx))
            max_jog = max(max_jog, max(jx, default=0.0))

            y_items = [(fy, fx, oy_q - fy) for fx, fy in yb_q.values()]
            py = _pack_ord_coords(y_items, is_x=False, dim_h=cand_h, span_max=vh_q)
            jy = [abs(tc - fc) for fc, _, tc, _ in py if abs(tc - fc) > 0.3]
            if len(jy) >= 4 or max(jy, default=0.0) >= 2.2 * cand_h:
                mid_x = vx0_q + vw_q * 0.5
                y_r = [it for it in y_items if abs(it[2]) < 0.05 or abs(it[2] - vh_q) < 0.05 or it[1] >= mid_x - 0.1]
                y_l = [it for it in y_items if it not in y_r]
                py = (
                    _pack_ord_coords(y_r, is_x=False, dim_h=cand_h, span_max=vh_q)
                    + _pack_ord_coords(y_l, is_x=False, dim_h=cand_h, span_max=vh_q)
                )
                jy = [abs(tc - fc) for fc, _, tc, _ in py if abs(tc - fc) > 0.3]
            for fc, _, tc, m in py:
                if abs(m - vh_q) < 0.05 and abs(tc - fc) > 0.3:
                    end_ovf += 1
            max_axis_jogs = max(max_axis_jogs, len(jy))
            max_jog = max(max_jog, max(jy, default=0.0))
        return end_ovf, max_axis_jogs, max_jog

    dim_txt_h = dim_h_cands[-1]
    best_score = (999999, 999999, 1e18)
    best_h = dim_h_cands[-1]
    picked = False
    for ch in dim_h_cands:
        eo, maj, mj = _eval_dim_h(ch)
        if eo == 0 and mj <= 2.2 * ch and maj <= 3:
            dim_txt_h = ch
            picked = True
            break
        if (eo, maj, mj) < best_score:
            best_score = (eo, maj, mj)
            best_h = ch
    if not picked:
        dim_txt_h = best_h

    ord_override["dimtxt"] = dim_txt_h
    ord_override["dimgap"] = max(0.5, round(0.16 * dim_txt_h, 2))
    ord_override["dimexe"] = max(0.8, round(0.25 * dim_txt_h, 2))
    ord_override["dimasz"] = round(max(1.2, 2.5 * sc_ui), 2)
    ord_override["dimexo"] = round(max(0.5, 1.0 * sc_ui), 2)
    x_top_off = max(8.5 * sc_ui, 3.0 * dim_txt_h)
    x_bot_off = max(7.0 * sc_ui, 2.5 * dim_txt_h)
    y_right_off = max(5.5 * sc_ui, 1.8 * dim_txt_h)
    y_left_off = max(6.5 * sc_ui, 2.2 * dim_txt_h)

    def _style_ord_dim_block(dim_obj, meas_val: float, side: str):
        """빨강 선(color=1) + 수평 노랑 문자(color=2, rot=0°, 도면 동일 h=dim_txt_h) + 정확한 소수점."""
        bname = dim_obj.dimension.dxf.get("geometry", "")
        if not bname or bname not in doc.blocks:
            return
        txt_fmt = _fmt_ord(meas_val)
        blk_d = doc.blocks.get(bname)
        for be in blk_d:
            bt = be.dxftype()
            if bt == "LINE":
                be.dxf.color = 1
            elif bt == "MTEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.char_height = dim_txt_h
                be.dxf.style = "Standard"
                be.text = f"\\A1;{txt_fmt}"
            elif bt == "TEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.height = dim_txt_h
                be.dxf.style = "Standard"
                be.dxf.text = txt_fmt

    def _fmt_dia_num(v: float) -> str:
        return f"{v:.0f}" if abs(v - round(v)) < 0.08 else f"{v:.1f}"

    def _add_callout_leader(
        cx: float, cy: float, r_touch: float,
        knee_x: float, knee_y: float,
        exit_side: str, label_txt: str, dim_h: float,
    ) -> None:
        """빨강 채움 화살표(SOLID) + 빨강 지시선/수평 랜딩선 + 노랑 치수 문자(MTEXT, 도면 동일 h)."""
        ang = math.atan2(knee_y - cy, knee_x - cx)
        tip_x = cx + r_touch * math.cos(ang)
        tip_y = cy + r_touch * math.sin(ang)
        vx_l, vy_l = knee_x - tip_x, knee_y - tip_y
        ln_l = math.hypot(vx_l, vy_l)
        if ln_l < 0.5:
            ux, uy = math.cos(ang), math.sin(ang)
        else:
            ux, uy = vx_l / ln_l, vy_l / ln_l
        nx, ny = -uy, ux
        asz = max(1.4, 0.52 * dim_h)
        aw = asz * 0.22
        b1 = (tip_x + ux * asz + nx * aw, tip_y + uy * asz + ny * aw)
        b2 = (tip_x + ux * asz - nx * aw, tip_y + uy * asz - ny * aw)
        msp.add_solid([(tip_x, tip_y), b1, b2, b2], dxfattribs={"layer": "DIM", "color": 1})
        msp.add_line((tip_x, tip_y), (knee_x, knee_y), dxfattribs={"layer": "DIM", "color": 1})
        land_len = max(2.2, 0.85 * dim_h)
        if exit_side == "LEFT":
            land_x = knee_x - land_len
            tx_m, ap_m = land_x - 0.8, 6  # MIDDLE_RIGHT
        else:
            land_x = knee_x + land_len
            tx_m, ap_m = land_x + 0.8, 4  # MIDDLE_LEFT
        msp.add_line((knee_x, knee_y), (land_x, knee_y), dxfattribs={"layer": "DIM", "color": 1})
        mt_c = msp.add_mtext(
            label_txt,
            dxfattribs={"layer": "주서", "color": 2, "char_height": dim_h, "style": "Standard"},
        )
        mt_c.set_location((tx_m, knee_y), attachment_point=ap_m)

    n_leaders = 0
    for vname, vx0, vy0, vw, vh, ox_tr, oy_tr, x_buckets, y_buckets, v_hcs in view_dim_queue:
        x_all_items = [(fx, fy, ox_tr - fx) for fx, fy in x_buckets.values()]
        packed_x_try = _pack_ord_coords(x_all_items, is_x=True, dim_h=dim_txt_h, span_max=vw)
        jogs_x = [abs(tc - fc) for fc, _, tc, _ in packed_x_try if abs(tc - fc) > 0.3]
        split_x = (len(jogs_x) >= 4) or (max(jogs_x, default=0.0) >= 2.2 * dim_txt_h)
        if split_x:
            mid_y = vy0 + vh * 0.5
            x_top_raw = [it for it in x_all_items if abs(it[2]) < 0.05 or abs(it[2] - vw) < 0.05 or it[1] >= mid_y - 0.1]
            x_bot_raw = [it for it in x_all_items if it not in x_top_raw]
            if x_bot_raw:
                bot_x_offset_by_view[vname] = max(18.0, 4.2 * dim_txt_h)
        else:
            x_top_raw = x_all_items
            x_bot_raw = []

        for xf, yf_src, xt, meas in _pack_ord_coords(x_top_raw, is_x=True, dim_h=dim_txt_h, span_max=vw):
            dim_x = msp.add_ordinate_x_dim(
                feature_location=(xf, yf_src),
                offset=(xt - xf, (oy_tr + x_top_off) - yf_src),
                origin=(ox_tr, oy_tr),
                dimstyle=dimstyle_name,
                override=ord_override,
                dxfattribs={"layer": "외형"},
            )
            dim_x.render()
            _style_ord_dim_block(dim_x, meas, "TOP")
            n_ord_dims += 1

        for xf, yf_src, xt, meas in _pack_ord_coords(x_bot_raw, is_x=True, dim_h=dim_txt_h, span_max=vw):
            dim_xb = msp.add_ordinate_x_dim(
                feature_location=(xf, yf_src),
                offset=(xt - xf, (vy0 - x_bot_off) - yf_src),
                origin=(ox_tr, oy_tr),
                dimstyle=dimstyle_name,
                override=ord_override,
                dxfattribs={"layer": "외형"},
            )
            dim_xb.render()
            _style_ord_dim_block(dim_xb, meas, "BOT")
            n_ord_dims += 1

        y_all_items = [(fy, fx, oy_tr - fy) for fx, fy in y_buckets.values()]
        packed_y_try = _pack_ord_coords(y_all_items, is_x=False, dim_h=dim_txt_h, span_max=vh)
        jogs_y = [abs(tc - fc) for fc, _, tc, _ in packed_y_try if abs(tc - fc) > 0.3]
        split_y = (len(jogs_y) >= 4) or (max(jogs_y, default=0.0) >= 2.2 * dim_txt_h)
        if split_y:
            mid_x = vx0 + vw * 0.5
            y_right_raw = [it for it in y_all_items if abs(it[2]) < 0.05 or abs(it[2] - vh) < 0.05 or it[1] >= mid_x - 0.1]
            y_left_raw = [it for it in y_all_items if it not in y_right_raw]
        else:
            y_right_raw = y_all_items
            y_left_raw = []

        for yf, xf_src, yt, meas in _pack_ord_coords(y_right_raw, is_x=False, dim_h=dim_txt_h, span_max=vh):
            dim_y = msp.add_ordinate_y_dim(
                feature_location=(xf_src, yf),
                offset=((ox_tr + y_right_off) - xf_src, yt - yf),
                origin=(ox_tr, oy_tr),
                dimstyle=dimstyle_name,
                override=ord_override,
                dxfattribs={"layer": "외형"},
            )
            dim_y.render()
            _style_ord_dim_block(dim_y, meas, "RIGHT")
            n_ord_dims += 1

        for yf, xf_src, yt, meas in _pack_ord_coords(y_left_raw, is_x=False, dim_h=dim_txt_h, span_max=vh):
            dim_yl = msp.add_ordinate_y_dim(
                feature_location=(xf_src, yf),
                offset=((vx0 - y_left_off) - xf_src, yt - yf),
                origin=(ox_tr, oy_tr),
                dimstyle=dimstyle_name,
                override=ord_override,
                dxfattribs={"layer": "외형"},
            )
            dim_yl.render()
            _style_ord_dim_block(dim_yl, meas, "LEFT")
            n_ord_dims += 1

        # 관통홀(HOLE) 지름·카운터보링 2중 지시선 / 탭(TAP) 사이즈 지시선 (규격별 대표 1곳)
        mnt_groups = [
            g for g in groups
            if g.entry_face == vname and g.is_mounting and g.mount_kind in ("HOLE", "TAP") and g.segs
        ]
        if mnt_groups:
            has_left_dim = bool(y_left_raw)
            has_right_dim = bool(y_right_raw)
            if not has_left_dim:
                exit_side = "LEFT"
                knee_x = vx0 - max(6.5 * sc_ui, 2.2 * dim_txt_h)
            elif not has_right_dim:
                exit_side = "RIGHT"
                knee_x = ox_tr + max(6.5 * sc_ui, 2.2 * dim_txt_h)
            else:
                exit_side = "LEFT"
                knee_x = vx0 - y_left_off - max(9.0 * sc_ui, 3.0 * dim_txt_h)

            by_spec: Dict[Tuple[str, str], List[FeatureGroup]] = defaultdict(list)
            for mg in mnt_groups:
                if mg.mount_kind == "HOLE":
                    dias_u = tuple(sorted(set(round(s.dia, 1) for s in mg.segs), reverse=True))
                    key_s = ("HOLE", ",".join(f"{d:.1f}" for d in dias_u))
                else:
                    m_tap = re.match(r"^(M\d+)", mg.work_spec or "")
                    tap_lbl = m_tap.group(1) if m_tap else "M?"
                    key_s = ("TAP", tap_lbl)
                by_spec[key_s].append(mg)

            used_ys: List[float] = []

            def _alloc_y(y_pref: float) -> float:
                min_gap = max(1.8 * dim_txt_h, 4.0 * sc_ui)
                if all(abs(y_pref - uy) >= min_gap for uy in used_ys):
                    used_ys.append(y_pref)
                    return y_pref
                for step in range(1, 20):
                    for sgn in (1.0, -1.0):
                        yc = y_pref + sgn * step * min_gap
                        if all(abs(yc - uy) >= min_gap for uy in used_ys):
                            used_ys.append(yc)
                            return yc
                used_ys.append(y_pref)
                return y_pref

            for (mkind, mkey), glist in by_spec.items():
                # exit_side에 가장 가까운 홀(동률 시 상단 우선 -> 좌상단 대표!)
                def _pick_key(gg: FeatureGroup) -> Tuple[float, float]:
                    p2 = project_to_view(vname, gg.anchor, dims)
                    px, py = vx0 + p2[0], vy0 + p2[1]
                    x_score = px if exit_side == "LEFT" else -px
                    return (round(x_score, 1), -py)

                rep = sorted(glist, key=_pick_key)[0]
                p2 = project_to_view(vname, rep.anchor, dims)
                cx_h, cy_h = vx0 + p2[0], vy0 + p2[1]
                if mkind == "HOLE":
                    dias_u = sorted(set(round(s.dia, 2) for s in rep.segs), reverse=True)
                    if len(dias_u) >= 2:
                        cb_d, in_d = dias_u[0], dias_u[-1]
                        dy_sep = max(5.5 * sc_ui, 2.4 * dim_txt_h)
                        y_top = _alloc_y(cy_h + 0.5 * dy_sep)
                        y_bot = _alloc_y(cy_h - 0.5 * dy_sep)
                        _add_callout_leader(cx_h, cy_h, cb_d * 0.5, knee_x, y_top, exit_side, f"Ø{_fmt_dia_num(cb_d)}", dim_txt_h)
                        _add_callout_leader(cx_h, cy_h, in_d * 0.5, knee_x, y_bot, exit_side, f"Ø{_fmt_dia_num(in_d)}", dim_txt_h)
                        n_leaders += 2
                    else:
                        in_d = dias_u[0]
                        y_c = _alloc_y(cy_h + max(4.5, 1.0 * dim_txt_h))
                        _add_callout_leader(cx_h, cy_h, in_d * 0.5, knee_x, y_c, exit_side, f"Ø{_fmt_dia_num(in_d)}", dim_txt_h)
                        n_leaders += 1
                else:
                    # TAP: 외측 챔퍼/코스메틱 원 반경 우선 참조
                    r_out = max(s.r for s in rep.segs)
                    for hcx, hcy, hcr in v_hcs:
                        if math.hypot(hcx - cx_h, hcy - cy_h) <= 0.35:
                            r_out = max(r_out, hcr)
                            break
                    y_c = _alloc_y(cy_h + max(5.5, 1.3 * dim_txt_h))
                    _add_callout_leader(cx_h, cy_h, r_out, knee_x, y_c, exit_side, mkey, dim_txt_h)
                    n_leaders += 1

    # =========================================================================
    # 2-5단계: 1SH10 시작 깊이 직선치수(DIMLINEAR) & 경사가공 각도치수(DIMANGULAR)
    # =========================================================================
    def _style_lin_dim_block(dim_obj, val_txt: str):
        bname = dim_obj.dimension.dxf.get("geometry", "")
        if not bname or bname not in doc.blocks:
            return
        blk_d = doc.blocks.get(bname)
        for be in blk_d:
            bt = be.dxftype()
            if bt in ("LINE", "SOLID", "ARC"):
                be.dxf.color = 1
            elif bt == "MTEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.char_height = dim_txt_h
                be.dxf.style = "Standard"
                be.text = f"\\A1;{val_txt}"
            elif bt == "TEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.height = dim_txt_h
                be.dxf.style = "Standard"
                be.dxf.text = val_txt

    def _style_ang_dim_block(dim_obj, val_txt: str):
        bname = dim_obj.dimension.dxf.get("geometry", "")
        if not bname or bname not in doc.blocks:
            return
        blk_d = doc.blocks.get(bname)
        for be in blk_d:
            bt = be.dxftype()
            if bt in ("LINE", "ARC", "SOLID"):
                be.dxf.color = 1
            elif bt == "MTEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.char_height = dim_txt_h
                be.dxf.style = "Standard"
                be.text = f"\\A1;{val_txt}"
            elif bt == "TEXT":
                be.dxf.color = 2
                be.dxf.rotation = 0.0
                be.dxf.height = dim_txt_h
                be.dxf.style = "Standard"
                be.dxf.text = val_txt

    lin_ang_override = dict(ord_override)
    lin_ang_override["dimasz"] = max(2.0, round(0.50 * dim_txt_h, 2))
    lin_ang_override["dimexo"] = 1.0
    lin_ang_override["dimexe"] = 1.2
    lin_ang_override["dimtih"] = 1
    lin_ang_override["dimtoh"] = 1

    # (A) 1SH10 시작 깊이 직선 치수 (동일 진입면·깊이·축 중복 시 대표 1곳만 표기)
    sh10_in_norm = {
        "LEFT":   np.array([1.0,  0.0,  0.0]),
        "RIGHT":  np.array([-1.0, 0.0,  0.0]),
        "TOP":    np.array([0.0,  1.0,  0.0]),
        "BOTTOM": np.array([0.0, -1.0,  0.0]),
        "FRONT":  np.array([0.0,  0.0,  1.0]),
        "BACK":   np.array([0.0,  0.0, -1.0]),
    }
    view_pref_sh = ["FRONT", "LEFT", "RIGHT", "TOP", "BOTTOM", "BACK"]
    sh10_done = set()
    n_sh10_dims = 0
    for g in groups:
        if not g.is_1sh10 or g.sh10_start_depth < 1.0:
            continue
        ax_k = tuple(round(abs(float(x)), 1) for x in g.axis)
        dedup_k = (g.entry_face, round(g.sh10_start_depth, 1), ax_k)
        if dedup_k in sh10_done:
            continue
        target_vn = None
        if smart_hidden is not None:
            for vn_c in view_pref_sh:
                if id(g) in smart_hidden[vn_c] and abs(float(np.dot(g.axis, view_normal_axis(vn_c)))) < 0.1:
                    target_vn = vn_c
                    break
        if target_vn is None:
            # 가장 가까운 측면 뷰 폴백
            best_c = (9999.0, None)
            for vn_c in view_pref_sh:
                if abs(float(np.dot(g.axis, view_normal_axis(vn_c)))) < 0.1:
                    dv_c = _depth_from_face_3d(g.anchor, vn_c, dims)
                    if dv_c < best_c[0]:
                        best_c = (dv_c, vn_c)
            target_vn = best_c[1]
        if target_vn is None:
            continue
        sh10_done.add(dedup_k)
        vx0_s, vy0_s = pos[target_vn]
        vw_s, vh_s = view_size(target_vn, dims)
        p_outer = g.anchor
        p_step = g.anchor + sh10_in_norm[g.entry_face] * g.sh10_start_depth
        o2 = project_to_view(target_vn, p_outer, dims)
        s2 = project_to_view(target_vn, p_step, dims)
        x1, y1 = vx0_s + o2[0], vy0_s + o2[1]
        x2, y2 = vx0_s + s2[0], vy0_s + s2[1]
        val_txt = _fmt_ord(g.sh10_start_depth)
        if abs(x2 - x1) >= abs(y2 - y1):
            off_d = max(10.0, 2.0 * dim_txt_h)
            # 블록 내부로 배치해 상단 X 누진치수와 겹침 방지
            if (y1 - vy0_s) >= off_d + 4.0:
                base_y = y1 - off_d
            else:
                base_y = y1 + off_d
            dim_l = msp.add_linear_dim(
                base=(0.5 * (x1 + x2), base_y),
                p1=(x1, y1),
                p2=(x2, y2),
                angle=0.0,
                dimstyle=dimstyle_name,
                override=lin_ang_override,
                dxfattribs={"layer": "DIM"},
            )
        else:
            off_d = max(10.0, 2.0 * dim_txt_h)
            if (vx0_s + vw_s - x1) >= off_d + 4.0:
                base_x = x1 + off_d
            else:
                base_x = x1 - off_d
            dim_l = msp.add_linear_dim(
                base=(base_x, 0.5 * (y1 + y2)),
                p1=(x1, y1),
                p2=(x2, y2),
                angle=90.0,
                dimstyle=dimstyle_name,
                override=lin_ang_override,
                dxfattribs={"layer": "DIM"},
            )
        dim_l.render()
        _style_lin_dim_block(dim_l, val_txt)
        n_sh10_dims += 1

    # (B) 경사가공 각도 치수 (add_angular_dim_3p 로 항상 예각 보장 + 외곽선 바깥 맞꼭지각 배치)
    ob_ang_cands: List[Tuple[str, FeatureGroup]] = []
    for ob in groups:
        if not any(s.is_oblique for s in ob.segs):
            continue
        if not ob.oblique_entry_face or ob.oblique_face_pt is None:
            continue
        if not (5.0 <= ob.oblique_angle_deg <= 85.0):
            continue
        # 진각이 보이는 대표 측면 뷰 1곳 선택
        cands_v = [vn_c for vn_c in view_pref_sh if abs(float(np.dot(ob.axis, view_normal_axis(vn_c)))) < 0.15]
        if not cands_v:
            continue
        chosen_vn = None
        if smart_hidden is not None:
            for vn_c in cands_v:
                if id(ob) in smart_hidden[vn_c]:
                    chosen_vn = vn_c
                    break
        if chosen_vn is None:
            chosen_vn = min(cands_v, key=lambda vn_c: _depth_from_face_3d(ob.oblique_face_pt, vn_c, dims))
        ob_ang_cands.append((chosen_vn, ob))

    ang_count_by_view: Dict[str, int] = defaultdict(int)
    for vn_c, _ in ob_ang_cands:
        ang_count_by_view[vn_c] += 1

    ang_done = set()
    placed_ang_by_view: Dict[str, List[Tuple[float, float, float]]] = defaultdict(list)
    n_ang_dims = 0
    for vn_c, ob in ob_ang_cands:
        vx0_a, vy0_a = pos[vn_c]
        pf2 = project_to_view(vn_c, ob.oblique_face_pt, dims)
        Vx, Vy = vx0_a + pf2[0], vy0_a + pf2[1]
        ang_int = round(ob.oblique_angle_deg)
        dk = (vn_c, round(Vx, 1), round(Vy, 1), ang_int)
        if dk in ang_done:
            continue
        ang_done.add(dk)

        # 블록 내부 방향 벡터 u_drill (oblique_face_pt -> 먼 쪽 끝점)
        p_ref_o, t_cyl_lo, t_cyl_hi, _, _, _, _ = _oblique_axis_extents(ob, cone_segs)
        p_lo_o = p_ref_o + t_cyl_lo * ob.axis
        p_hi_o = p_ref_o + t_cyl_hi * ob.axis
        p_far_o = p_lo_o if np.linalg.norm(p_lo_o - ob.oblique_face_pt) >= np.linalg.norm(p_hi_o - ob.oblique_face_pt) else p_hi_o
        far2 = project_to_view(vn_c, p_far_o, dims)
        dx_d, dy_d = (vx0_a + far2[0]) - Vx, (vy0_a + far2[1]) - Vy
        dl_d = math.hypot(dx_d, dy_d)
        if dl_d < 1e-4:
            continue
        u_drill = np.array([dx_d / dl_d, dy_d / dl_d], dtype=np.float64)

        # 진입 외곽면 변 접선 단위벡터 u_edge를 3D 외적(뷰 법선 × 진입면 법선)으로 정확히 계산!
        edge_dir_3d = np.cross(VIEW_OUT_NORMAL[vn_c], VIEW_OUT_NORMAL[ob.oblique_entry_face])
        en3 = float(np.linalg.norm(edge_dir_3d))
        if en3 < 1e-4:
            continue
        e0_2 = project_to_view(vn_c, ob.oblique_face_pt, dims)
        e1_2 = project_to_view(vn_c, ob.oblique_face_pt + edge_dir_3d, dims)
        te_x, te_y = e1_2[0] - e0_2[0], e1_2[1] - e0_2[1]
        ten = math.hypot(te_x, te_y)
        if ten < 1e-4:
            continue
        t1 = np.array([te_x / ten, te_y / ten], dtype=np.float64)
        t2 = -t1
        u_edge = t1 if float(np.dot(t1, u_drill)) >= float(np.dot(t2, u_drill)) else t2

        # 외곽선 바깥쪽 맞꼭지각 방향 (-u_edge, -u_drill)
        bis = -u_edge - u_drill
        bn = float(np.linalg.norm(bis))
        if bn < 1e-4:
            continue
        bis /= bn

        R_arc = max(10.5, 2.2 * dim_txt_h)
        for _ in range(8):
            bx_t = Vx + R_arc * bis[0]
            by_t = Vy + R_arc * bis[1]
            if all(math.hypot(bx_t - px, by_t - py) >= max(9.0, 2.0 * dim_txt_h) for px, py, _ in placed_ang_by_view[vn_c]):
                break
            R_arc += 1.6 * dim_txt_h
        placed_ang_by_view[vn_c].append((Vx + R_arc * bis[0], Vy + R_arc * bis[1], R_arc))

        # 하단 외곽선 바깥으로 각도치수가 내려가면 작업지시서를 자동으로 아래로 이격!
        if vn_c in ("LEFT", "RIGHT", "BACK") and (Vy + R_arc * bis[1]) < vy0_a - 2.0:
            need_bot_off = (vy0_a - (Vy + R_arc * bis[1])) + 1.4 * dim_txt_h
            bot_x_offset_by_view[vn_c] = max(bot_x_offset_by_view[vn_c], need_bot_off)

        ext_len = R_arc + 4.0
        p1_a = np.array([Vx, Vy]) - ext_len * u_edge
        p2_a = np.array([Vx, Vy]) - ext_len * u_drill

        # 포트명 부기 조건: 동일 뷰 경사드릴 >= 3개 또는 인접(dist < 22mm)
        need_port = ang_count_by_view[vn_c] >= 3
        if not need_port:
            for vn_o, ob_o in ob_ang_cands:
                if vn_o == vn_c and ob_o is not ob:
                    op2 = project_to_view(vn_c, ob_o.oblique_face_pt, dims)
                    if math.hypot((vx0_a + op2[0]) - Vx, (vy0_a + op2[1]) - Vy) < 22.0:
                        need_port = True
                        break
        txt_ang = f"{ang_int}°"
        if need_port:
            p_own = ob.parent_group if ob.parent_group is not None else ob
            p_lbl = _group_port_label(p_own.entry_face, p_own)
            if p_lbl and not p_lbl.startswith("OB"):
                txt_ang = f"{ang_int}°({p_lbl})"

        # add_angular_dim_3p는 항상 짧은 예각 원호로 작도
        ang_ov = dict(lin_ang_override)
        ang_ov["dimtad"] = 0
        dim_a = msp.add_angular_dim_3p(
            base=(Vx + R_arc * bis[0], Vy + R_arc * bis[1]),
            center=(Vx, Vy),
            p1=(float(p1_a[0]), float(p1_a[1])),
            p2=(float(p2_a[0]), float(p2_a[1])),
            dimstyle=dimstyle_name,
            override=ang_ov,
            dxfattribs={"layer": "DIM"},
        )
        dim_a.render()
        _style_ang_dim_block(dim_a, txt_ang)
        n_ang_dims += 1

    today = datetime.date.today().strftime("%Y.%m.%d")

    # =========================================================================
    # 투상도 근처 작업지시서 (노랑색 layer="주서", color=2, h=7.0)
    #   평면(TOP): 우측 / 정면(FRONT): 좌상단 녹색 박스+지시선 / 저면(BOTTOM): 우측
    #   좌측면(LEFT), 우측면(RIGHT), 배면(BACK): 하단
    # =========================================================================
    def _add_work_mtext(lines_f: List[str], x_pos: float, y_pos: float, h: Optional[float] = None):
        if not lines_f:
            return
        h_use = work_txt_h if h is None else h
        txt_m = "\\P".join(ln.replace("\n", "\\P") for ln in lines_f)
        mt = msp.add_mtext(txt_m, dxfattribs={"layer": "주서", "color": 2, "char_height": h_use, "style": "Standard"})
        mt.set_location((x_pos, y_pos), attachment_point=1)  # TOP_LEFT

    # 1) 평면(TOP) — 우측
    right_work_off = max(18.0 * sc_ui, y_right_off + 2.8 * dim_txt_h)
    tx_top, ty_top = pos["TOP"][0] + W + right_work_off, pos["TOP"][1] + D - 2.0 * sc_ui
    _add_work_mtext(work_lines_by_face["TOP"], tx_top, ty_top)

    # 2) 정면(FRONT) — 좌상단 녹색(color=3) 박스 + 지시선 (글자 절대 박스 이탈 금지!)
    if work_lines_by_face["FRONT"]:
        fx0, fy0 = pos["FRONT"]
        # 항상 실측 폭(front_box_w) 그대로 유지, TOP 좌측 경계 및 X 치수선과 분리!
        box_x1 = min(pos["TOP"][0] - max(14.0 * sc_ui, 2.0 * dim_txt_h), fx0 - max(12.0 * sc_ui, 1.8 * dim_txt_h))
        box_x0 = box_x1 - front_box_w
        box_y0 = fy0 + H + max(18.0 * sc_ui, x_top_off + 2.2 * dim_txt_h)
        box_y1 = box_y0 + front_box_h
        top_ceiling = pos["TOP"][1] + D + 10.0 * sc_ui
        if box_y1 > top_ceiling:
            box_y1 = top_ceiling
            box_y0 = box_y1 - front_box_h
        msp.add_lwpolyline(
            [(box_x0, box_y1), (box_x1, box_y1), (box_x1, box_y0), (box_x0, box_y0)],
            close=True,
            dxfattribs={"layer": "외형", "color": 3},
        )
        # 박스 우하단 -> FRONT 좌상단 모서리 녹색 지시선
        msp.add_line(
            (box_x1 - min(8.0 * sc_ui, front_box_w * 0.08), box_y0),
            (fx0, fy0 + H),
            dxfattribs={"layer": "외형", "color": 3},
        )
        _add_work_mtext(work_lines_by_face["FRONT"], box_x0 + box_pad_x, box_y1 - box_pad_y)

    # 3) 저면(BOTTOM) — 우측
    tx_bot, ty_bot = pos["BOTTOM"][0] + W + right_work_off, pos["BOTTOM"][1] + D - 2.0 * sc_ui
    _add_work_mtext(work_lines_by_face["BOTTOM"], tx_bot, ty_bot)

    # 4) 좌측면(LEFT), 우측면(RIGHT), 배면(BACK) — 하단 (하단 X 치수선 존재 시 자동 이격)
    bot_work_off = max(6.0 * sc_ui, 1.6 * work_txt_h)
    for fn_b in ("LEFT", "RIGHT", "BACK"):
        _add_work_mtext(work_lines_by_face[fn_b], pos[fn_b][0] - 4.0 * sc_ui, pos[fn_b][1] - bot_work_off - bot_x_offset_by_view[fn_b])

    # =========================================================================
    # 표제란 기입 (LCD-CHS-26-41088.dwg 실측 셀 위치 — MTEXT, layer="주서", Standard)
    # =========================================================================
    if use_tpl:
        def put_cell_m(key: str, text: str):
            px_c, py_c, h_c = TPL_TITLE_CELLS[key]
            mt = msp.add_mtext(
                text,
                dxfattribs={"layer": "주서", "char_height": h_c * tpl_scale, "style": "Standard"},
            )
            mt.set_location((sx(px_c), sy(py_c)), attachment_point=1)  # TOP_LEFT (41088 원본 동일!)

        put_cell_m("grp_name",  "LIMSCO")
        put_cell_m("part_name", title)
        put_cell_m("dwg_no",    dwg_no)
        put_cell_m("material",  material)
        put_cell_m("author",    author)
        put_cell_m("date",      today)
    else:
        msp.add_lwpolyline([(0, 0), (sheet_w, 0), (sheet_w, sheet_h), (0, sheet_h)], close=True, dxfattribs={"layer": "0"})
        tb_x, tb_y, tb_w, tb_h = sheet_w - 220.0, 14.0, 206.0, 44.0
        msp.add_lwpolyline([(tb_x, tb_y), (tb_x + tb_w, tb_y), (tb_x + tb_w, tb_y + tb_h), (tb_x, tb_y + tb_h)], close=True, dxfattribs={"layer": "외형"})
        msp.add_mtext(f"{title}\\P{dwg_no}\\P{material} / {author} / {today}", dxfattribs={"layer": "주서", "char_height": 5.0, "style": "Standard"}).set_location((tb_x + 10.0, tb_y + tb_h - 6.0), attachment_point=1)

    _sanitize_dxf_fonts(doc)
    out_dxf.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_dxf))
    tpl_info = f"템플릿 {template_path.name} (scale {tpl_scale:.2f})" if use_tpl else f"자체 도곽 {sheet_name}"
    print(f"[DXF OK] {out_dxf} ({out_dxf.stat().st_size:,} bytes | {tpl_info} | 은선={hidden_mode} | 생략={skipped_opp}건 | 원뿔={n_cone_drawn} | 각인={n_eng_drawn}선분 | 누진치수={n_ord_dims}개 | 지시선={n_leaders}개 | 1SH10치수={n_sh10_dims}개 | 각도치수={n_ang_dims}개 | 치수글자={dim_txt_h:.1f})")
    return doc


# =============================================================================
# 5. AutoCAD LT 2015 accoreconsole.exe (DXF -> DWG, ASCII 스테이징)
# =============================================================================
def convert_dxf_to_dwg(dxf_path: Path, dwg_path: Path) -> bool:
    accore = next((p for p in ACCORE_CANDIDATES if Path(p).exists()), None)
    if not accore:
        print("[SKIP] accoreconsole.exe 없음 — DWG 변환 생략")
        return False
    STAGE_DWG.mkdir(parents=True, exist_ok=True)
    s_in = STAGE_DWG / "in.dxf"
    s_out = STAGE_DWG / "out.dwg"
    s_scr = STAGE_DWG / "to_dwg.scr"
    if s_out.exists():
        s_out.unlink()
    shutil.copy2(dxf_path, s_in)
    scr = f'_.SAVEAS\r\n2004\r\n"{s_out}"\r\n_.QUIT\r\n_Y\r\n'
    s_scr.write_bytes(scr.encode("ascii"))
    proc = subprocess.run(
        [accore, "/i", str(s_in), "/s", str(s_scr)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if s_out.exists() and s_out.stat().st_size > 1000:
        try:
            shutil.copy2(s_out, dwg_path)
            print(f"[DWG OK] {dwg_path} ({dwg_path.stat().st_size:,} bytes | exit={proc.returncode})")
        except PermissionError:
            alt_dwg = dwg_path.with_name(dwg_path.stem + "_REV2" + dwg_path.suffix)
            shutil.copy2(s_out, alt_dwg)
            print(f"[DWG OK - 기존 파일 열림으로 새 이름으로 저장] {alt_dwg} ({alt_dwg.stat().st_size:,} bytes | exit={proc.returncode})")
        return True
    print(f"[DWG FAIL] exit={proc.returncode}")
    print(proc.stdout.decode("cp949", errors="ignore")[-400:])
    return False


# =============================================================================
# 6. 고해상도 2D 미리보기 PNG 렌더러 (PIL)
# =============================================================================
def _draw_dashed_line(draw: ImageDraw.ImageDraw, p0, p1, color, width: int, pattern: List[float]):
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy)
    if L < 1.0:
        return
    ux, uy = dx / L, dy / L
    pos = 0.0
    i = 0
    while pos < L:
        seg = pattern[i % len(pattern)]
        nxt = min(L, pos + seg)
        if i % 2 == 0:
            draw.line((x0 + ux * pos, y0 + uy * pos, x0 + ux * nxt, y0 + uy * nxt), fill=color, width=width)
        pos = nxt
        i += 1


def render_dxf_preview_png(doc: ezdxf.document.Drawing, out_png: Path, target_w: int = 2400):
    msp = doc.modelspace()
    xs, ys = [], []

    def gather_bbox(e):
        t = e.dxftype()
        if t == "LWPOLYLINE":
            for pt in e.get_points("xy"):
                xs.append(pt[0]); ys.append(pt[1])
        elif t == "LINE":
            xs.extend([e.dxf.start.x, e.dxf.end.x]); ys.extend([e.dxf.start.y, e.dxf.end.y])
        elif t in ("CIRCLE", "ARC"):
            cx_b, cy_b, r_b = e.dxf.center.x, e.dxf.center.y, e.dxf.radius
            xs.extend([cx_b - r_b, cx_b + r_b]); ys.extend([cy_b - r_b, cy_b + r_b])
        elif t == "INSERT":
            for ve in e.virtual_entities():
                gather_bbox(ve)

    for e in msp:
        gather_bbox(e)
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    pad = max(max_x - min_x, max_y - min_y) * 0.015
    dw = (max_x - min_x) + 2 * pad
    dh = (max_y - min_y) + 2 * pad
    scale = (target_w - 40) / dw
    img_w = target_w
    img_h = int(dh * scale + 40)

    img = Image.new("RGB", (img_w, img_h), (16, 21, 28))
    draw = ImageDraw.Draw(img)

    def to_px(x: float, y: float) -> Tuple[float, float]:
        return (20.0 + (x - min_x + pad) * scale, img_h - 20.0 - (y - min_y + pad) * scale)

    font_cache: Dict[int, ImageFont.FreeTypeFont] = {}

    def get_font(h_mm: float):
        px = max(9, int(round(h_mm * scale)))
        if px not in font_cache:
            try:
                font_cache[px] = ImageFont.truetype(WIN_MALGUN, px)
            except Exception:
                font_cache[px] = ImageFont.load_default()
        return font_cache[px]

    def lay_col_lt(ename: str) -> Tuple[Tuple[int, int, int], str]:
        if ename in doc.layers:
            l = doc.layers.get(ename)
            return ACI_RGB.get(l.dxf.color, (230, 236, 245)), l.dxf.linetype.upper()
        return (230, 236, 245), "CONTINUOUS"

    def draw_entity(e):
        t = e.dxftype()
        if t == "INSERT":
            for ve in e.virtual_entities():
                draw_entity(ve)
            return
        col, lt = lay_col_lt(e.dxf.layer)
        # 엔티티 직접 지정 색상(녹색 박스 color=3, 빨강 치수선 color=1, 노랑 치수 문자 color=2) 우선 반영
        if e.dxf.hasattr("color") and e.dxf.color not in (0, 256):
            col = ACI_RGB.get(e.dxf.color, col)
        w = 2 if e.dxf.layer in ("외형", "0") else 1
        if t == "LINE":
            p0 = to_px(e.dxf.start.x, e.dxf.start.y)
            p1 = to_px(e.dxf.end.x, e.dxf.end.y)
            if "DASH" in lt:
                _draw_dashed_line(draw, p0, p1, col, w, [9, 5])
            elif "CENTER" in lt:
                _draw_dashed_line(draw, p0, p1, col, w, [16, 5, 3, 5])
            else:
                draw.line((p0, p1), fill=col, width=w)
        elif t == "LWPOLYLINE":
            pts = [to_px(p[0], p[1]) for p in e.get_points("xy")]
            if e.closed and len(pts) >= 2:
                pts.append(pts[0])
            if len(pts) >= 2:
                draw.line(pts, fill=col, width=w)
        elif t == "CIRCLE":
            cx, cy = to_px(e.dxf.center.x, e.dxf.center.y)
            r = e.dxf.radius * scale
            if r < 0.8:
                return
            if "DASH" in lt:
                segs = 32
                for i in range(0, segs, 2):
                    a0 = 2 * math.pi * i / segs
                    a1 = 2 * math.pi * (i + 1) / segs
                    draw.line((cx + r * math.cos(a0), cy - r * math.sin(a0), cx + r * math.cos(a1), cy - r * math.sin(a1)), fill=col, width=w)
            else:
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=col, width=w)
        elif t == "ARC":
            cx, cy = to_px(e.dxf.center.x, e.dxf.center.y)
            r = e.dxf.radius * scale
            if r < 0.8:
                return
            a0 = float(e.dxf.start_angle) % 360.0
            a1 = float(e.dxf.end_angle) % 360.0
            if a1 <= a0:
                a1 += 360.0
            sweep = a1 - a0
            steps = max(8, int(math.ceil(sweep / 4.0)))
            pts = []
            for k in range(steps + 1):
                ang = math.radians(a0 + sweep * k / steps)
                pts.append((cx + r * math.cos(ang), cy - r * math.sin(ang)))
            if "DASH" in lt:
                for i in range(0, len(pts) - 1, 2):
                    draw.line((pts[i], pts[i + 1]), fill=col, width=w)
            else:
                draw.line(pts, fill=col, width=w)
        elif t == "SOLID":
            pts = [to_px(e.dxf.vtx0.x, e.dxf.vtx0.y), to_px(e.dxf.vtx1.x, e.dxf.vtx1.y), to_px(e.dxf.vtx2.x, e.dxf.vtx2.y), to_px(e.dxf.vtx3.x, e.dxf.vtx3.y)]
            draw.polygon(pts, fill=col)
        elif t in ("TEXT", "MTEXT"):
            txt = e.dxf.text if t == "TEXT" else e.plain_text()
            if not txt.strip():
                return
            h_mm = float(e.dxf.height if t == "TEXT" else e.dxf.char_height)
            if h_mm <= 0.05:
                return  # 템플릿 내 숨김/비표시 주석(h=0) 제외
            fnt = get_font(h_mm)
            rot = float(e.dxf.get("rotation", 0.0))
            if t == "TEXT":
                al, p1, p2 = e.get_placement()
                pos_pt = p2 if (al != TextEntityAlignment.LEFT and p2 is not None) else p1
                x, y = to_px(pos_pt[0], pos_pt[1])
                anc_map = {
                    TextEntityAlignment.LEFT: "ls",
                    TextEntityAlignment.BOTTOM_CENTER: "ms",
                    TextEntityAlignment.TOP_LEFT: "lt",
                    TextEntityAlignment.MIDDLE_LEFT: "lm",
                    TextEntityAlignment.MIDDLE_CENTER: "mm",
                }
                anchor = anc_map.get(al, "ls")
            else:
                x, y = to_px(e.dxf.insert.x, e.dxf.insert.y)
                att = int(e.dxf.get("attachment_point", 1))
                att_map = {1: "lt", 2: "mt", 3: "rt", 4: "lm", 5: "mm", 6: "rm", 7: "lb", 8: "mb", 9: "rb"}
                anchor = att_map.get(att, "lt")
            if t == "MTEXT":
                lines_m = [ln for ln in re.split(r"\\P|\n", txt)]
                # MTEXT 회전/멀티라인 처리
                if len(lines_m) > 1:
                    lh = h_mm * scale * 1.45
                    for li, ln in enumerate(lines_m):
                        draw.text((x, y + li * lh), ln, font=fnt, fill=col, anchor="lt")
                    return
                clean_txt = lines_m[0].strip() if lines_m else ""
            else:
                clean_txt = txt.replace("\n", " ").strip()
            if not clean_txt:
                return
            if abs(rot) > 1.0:
                bb = draw.textbbox((0, 0), clean_txt, font=fnt)
                tw = max(4, int(bb[2] - bb[0]) + 6)
                th = max(4, int(bb[3] - bb[1]) + 6)
                tmp = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
                td = ImageDraw.Draw(tmp)
                td.text((tw / 2, th / 2), clean_txt, font=fnt, fill=col + (255,), anchor="mm")
                rot_img = tmp.rotate(rot, expand=True)
                img.paste(rot_img, (int(x - rot_img.width / 2), int(y - rot_img.height / 2)), rot_img)
            else:
                draw.text((x, y), clean_txt, font=fnt, fill=col, anchor=anchor)

    for e in msp:
        if e.dxftype() == "DIMENSION":
            for ve in e.virtual_entities():
                draw_entity(ve)
        else:
            draw_entity(e)

    img.save(str(out_png))
    print(f"[PNG OK] {out_png} ({img_w}×{img_h} px | {out_png.stat().st_size:,} bytes)")


# =============================================================================
# 7. PRT 입력 처리 (동일 이름 STP 우선, 없으면 --force-creo 시 Creo 추출)
# =============================================================================
def resolve_step_from_input(inp: Path, force_creo: bool = False) -> Path:
    suf = inp.suffix.lower()
    if suf in (".stp", ".step"):
        return inp
    # .prt 또는 .prt.1 처리
    stem_base = re.sub(r"\.prt(\.\d+)?$", "", inp.name, flags=re.I)
    had_existing_stp = False
    if not force_creo:
        for cand in [inp.parent / f"{stem_base}.stp", inp.parent / f"{stem_base}_assy.stp", inp.parent / f"{stem_base}.step"]:
            if cand.exists():
                if inp.stat().st_mtime > cand.stat().st_mtime + 2.0:
                    print(f"[INFO] PRT({inp.name})가 기존 STEP({cand.name})보다 최신입니다 — Creo로 최신 STEP 자동 추출...")
                    had_existing_stp = True
                    break
                print(f"[INFO] PRT와 대응되는 기존 STEP 자동 사용: {cand.name}")
                return cand
    else:
        for cand in [inp.parent / f"{stem_base}.stp", inp.parent / f"{stem_base}_assy.stp", inp.parent / f"{stem_base}.step"]:
            if cand.exists():
                had_existing_stp = True
                break
    if not Path(CREO_BAT).exists():
        raise FileNotFoundError(f"대응 STEP이 없으며 Creo 실행 파일을 찾을 수 없습니다: {CREO_BAT}")
    # ASCII 스테이징 캐시 재사용 (이미 입력 PRT보다 최신 추출본이 존재하면 Creo 재실행 생략)
    STAGE_PRT.mkdir(parents=True, exist_ok=True)
    cached_stp = STAGE_PRT / f"{stem_base}_latest.stp"
    if (not force_creo) and cached_stp.exists() and cached_stp.stat().st_size > 10000:
        if cached_stp.stat().st_mtime >= inp.stat().st_mtime - 1.0:
            print(f"[INFO] 스테이징 최신 STEP 캐시 재사용: {cached_stp.name}")
            return cached_stp

    # ASCII 스테이징에서 Creo 7.0으로 STEP 내보내기 (시작 크래시 대비 최대 2회 자동 재시도)
    s_prt = STAGE_PRT / "model.prt.1"
    s_stp = STAGE_PRT / "model.stp"
    shutil.copy2(inp, s_prt)
    cfg = f"template_solidpart {TEMPLATE_PRT}\nfile_open_default_folder working_directory\ntrail_dir {STAGE_PRT}\n"
    (STAGE_PRT / "config.pro").write_text(cfg, encoding="utf-8")
    trail = """!trail file version No. 1961
!Creo  TM  7.0  (c) 2020 by PTC Inc.  All Rights Reserved.
~ Command `ProCmdModelOpen` 
~ Input `file_open` `Inputname` `model.prt.1`
~ Activate `file_open` `Open`
~ Command `ProCmdModelSaveAs` 
~ Select `file_saveas` `type_option` 1 `db_539`
~ Input `file_saveas` `Inputname` `model.stp`
~ Activate `file_saveas` `OK`
~ Activate `intf_export` `ok_btn`
~ Command `ProCmdExit` 
~ Activate `Message Dialog: Warning` `OK`
"""
    (STAGE_PRT / "export.txt").write_text(trail, encoding="utf-8")
    done_ok = False
    for attempt in range(1, 4):
        if s_stp.exists():
            s_stp.unlink()
        for stale in ("std.out", "traceback.log"):
            sp = STAGE_PRT / stale
            if sp.exists():
                try:
                    sp.unlink()
                except Exception:
                    pass
        proc = subprocess.Popen(
            [CREO_BAT, "-g:no_graphics", "-i:rpc_input", "export.txt"],
            cwd=str(STAGE_PRT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        last_sz = -1
        stable_cnt = 0
        deadline = time.time() + 120.0
        while time.time() < deadline:
            if s_stp.exists():
                sz = s_stp.stat().st_size
                if sz > 10000:
                    if sz == last_sz:
                        stable_cnt += 1
                    else:
                        stable_cnt = 0
                        last_sz = sz
                    if stable_cnt >= 2:
                        try:
                            with s_stp.open("rb") as fh:
                                fh.seek(max(0, sz - 512))
                                tail = fh.read()
                            if b"END-ISO-10303-21;" in tail:
                                done_ok = True
                                break
                        except Exception:
                            pass
            if proc.poll() is not None and s_stp.exists() and s_stp.stat().st_size > 10000:
                done_ok = True
                break
            if proc.poll() is not None and not s_stp.exists():
                break
            time.sleep(1.0)

        # 자발 종료 3초 대기 후, 종료 확인 대화상자에 멈춘 경우 해당 PID 트리만 안전 종료
        if proc.poll() is None:
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        if done_ok and s_stp.exists():
            break
        if attempt < 3:
            print(f"[WARN] Creo STEP 자동 추출 실패(시도 {attempt}/3) — 자동 재시도...")
            time.sleep(1.5)
    if not done_ok or not s_stp.exists():
        raise RuntimeError("Creo PRT -> STEP 자동 추출에 실패했습니다. Creo에서 직접 STEP으로 저장 후 실행하세요.")
    if had_existing_stp:
        # 기존 구버전 STEP 원본 보호: 스테이징 사본 반환
        out_stp = STAGE_PRT / f"{stem_base}_latest.stp"
        shutil.copy2(s_stp, out_stp)
        print(f"[INFO] 기존 STEP 원본 보호를 위해 최신 추출본 사용: {out_stp}")
        return out_stp
    out_stp = inp.parent / f"{stem_base}.stp"
    shutil.copy2(s_stp, out_stp)
    return out_stp


def main() -> int:
    parser = argparse.ArgumentParser(description="LIMSCO 3D(STEP/PRT) -> 2D AutoCAD(DXF/DWG/PNG) 초안 자동 변환기")
    parser.add_argument("input", help="입력 3D 파일 (.stp / .step / .prt / .prt.1)")
    parser.add_argument("--out-dir", default=None, help="출력 폴더 (생략 시 입력 파일 폴더)")
    parser.add_argument("--title", default=None, help="표제란 품명")
    parser.add_argument("--dwg-no", default=None, help="표제란 도번")
    parser.add_argument("--material", default="AL6061-T6", help="재질 (기본: AL6061-T6)")
    parser.add_argument("--author", default="최 헌 섭", help="작성자")
    parser.add_argument("--no-dwg", action="store_true", help="DWG 변환 생략")
    parser.add_argument("--no-preview", action="store_true", help="PNG 미리보기 생략")
    parser.add_argument("--force-creo", action="store_true", help="PRT 입력 시 Creo로 STEP 강제 추출")
    parser.add_argument("--template", default=str(DEFAULT_TEMPLATE_DXF), help="도면 템플릿 경로 (.dxf/.dwg, 기본: LIMSCO-41088-TEMPLET.dxf)")
    parser.add_argument("--no-template", action="store_true", help="템플릿 미사용 (자체 ISO 도곽 생성)")
    parser.add_argument("--show-opposite-hidden", action="store_true", help="반대편 가공부 은선까지 모두 표시 (기본: 제거)")
    parser.add_argument("--hidden-mode", choices=["smart", "all"], default="smart", help="내부 은선 표현 모드: smart=발주도면 기준 근접/중요부 선별(기본), all=전체 표시")
    args = parser.parse_args()

    inp = Path(args.input).resolve()
    if not inp.exists():
        print(f"[ERROR] 파일이 존재하지 않습니다: {inp}")
        return 1

    stp_path = resolve_step_from_input(inp, force_creo=args.force_creo)
    out_dir = Path(args.out_dir).resolve() if args.out_dir else inp.parent
    base = re.sub(r"(_assy)?\.(stp|step|prt(\.\d+)?)$", "", inp.name, flags=re.I)

    out_dxf = out_dir / f"{base}_2D_DRAFT.dxf"
    out_dwg = out_dir / f"{base}_2D_DRAFT.dwg"
    out_png = out_dir / f"{base}_2D_DRAFT_preview.png"

    print(f"[PARSE] {stp_path}")
    dims, cyls, meta = parse_manifold_step(stp_path)
    groups = group_features(cyls, dims, meta.get("cone_segs", []), meta.get("face_extra_edges", []))

    # 대응 Creo .prt 자동 탐색 -> 가공홀/캐비티 파일명 & font3d 각인 추출 -> 포트명/M1.. 배정
    prt_path = find_companion_prt(inp)
    prt_meta = parse_creo_prt_metadata(prt_path)
    bind_prt_cavities_to_groups(groups, dims, prt_meta, cone_segs=meta.get("cone_segs", []))
    face_port_names, engraved_on_face = assign_port_names(
        groups, dims, meta.get("engravings", []), prt_meta, cone_segs=meta.get("cone_segs", [])
    )
    meta["face_port_names"] = face_port_names
    meta["engraved_on_face"] = engraved_on_face
    meta["annotated_on_face"] = prt_meta.get("annotated_on_face", set())
    meta["opp_machined_on_face"] = prt_meta.get("opp_machined_on_face", set())
    meta["projected_annot_notes"] = prt_meta.get("projected_annot_notes", [])
    meta["prt_meta"] = prt_meta

    print(f"  솔리드 {meta['n_solids']}개 중 본체 #{meta['selected_solid']} 선택 | 블록 {dims[0]:.1f}×{dims[1]:.1f}×{dims[2]:.1f} mm")
    print(f"  원통면 {meta['n_raw_cyls']}개 → 병합 {meta['n_merged_cyls']}개 | 원뿔/챔퍼 {len(meta.get('cone_segs', []))}개 | 토러스 {len(meta.get('torus_segs', []))}개 | 각인 선분 {len(meta.get('engravings', []))}개 → 가공 피처 그룹 {len(groups)}개")
    if prt_path:
        mt_info = f" | 모델트리명 {len(prt_meta.get('named_features', []))}건 중 {prt_meta.get('bound_model_tree_cnt', 0)}건 매칭" if prt_meta.get("named_features") else ""
        an_info = f" | 3D주석 {len(prt_meta.get('annotation_notes', []))}건 중 {prt_meta.get('bound_annot_note_cnt', 0)}건 매칭" if prt_meta.get("annotation_notes") else ""
        print(f"  [PRT] {prt_path.name} | 가공홀 파일 {prt_meta['hole_files']} | font3d 각인 {prt_meta['font3d_texts']}{mt_info}{an_info}")
    for g in groups:
        eng_tag = "각인" if g.is_engraved else ("캐비티" if g.is_cavity else "자동번호")
        print(f"    {g.port_name or g.fid:10s} [{g.entry_face:8s}] ({eng_tag:4s}) ({g.anchor[0]:5.1f},{g.anchor[1]:5.1f},{g.anchor[2]:5.1f})  {g.work_spec.replace(chr(10),' ')}")

    title = args.title or base.upper()
    dwg_no = args.dwg_no or f"DRAFT-{base.upper()[:18]}"
    tpl_path = None if args.no_template else Path(args.template).resolve()
    doc = build_2d_dxf(
        out_dxf, dims, cyls, groups, title, dwg_no, args.material, args.author,
        template_path=tpl_path,
        hide_opposite=not args.show_opposite_hidden,
        hidden_mode=args.hidden_mode,
        extra_meta=meta,
    )

    if not args.no_dwg:
        convert_dxf_to_dwg(out_dxf, out_dwg)
    if not args.no_preview:
        render_dxf_preview_png(doc, out_png)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
main.py
A* (A-Star) 알고리즘 기반 주요 거점(교차로·지점) 간 최단 경로 탐색 네비게이션 및
단계별 동작 모형 시각화용 FastAPI 백엔드 서버
(Google Cloud Run 배포 및 Google Apps Script UrlFetchApp 연동 지원)
"""

from __future__ import annotations

import heapq
import math
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

import uvicorn
from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator


# ============================================================================
# 1. Pydantic v2 입력/출력 데이터 모델 및 입력값 검증
# ============================================================================


class RoadNode(BaseModel):
    """네비게이션 도로망의 주요 거점(교차로·지점) 정점 모델"""

    id: str = Field(..., min_length=1, max_length=32, description="거점 고유 식별자 (예: A, 강남역)")
    label: Optional[str] = Field(default=None, max_length=64, description="화면 표시용 거점 이름")
    x: Optional[float] = Field(default=None, ge=0, le=1000, description="지도 캔버스 X 좌표 (0~1000)")
    y: Optional[float] = Field(default=None, ge=0, le=500, description="지도 캔버스 Y 좌표 (0~500)")

    @model_validator(mode="after")
    def normalize_fields(self) -> "RoadNode":
        """정점 ID 앞뒤 공백을 제거하고, 라벨이 비어 있으면 ID로 보완합니다."""
        cleaned_id = self.id.strip()
        if not cleaned_id:
            raise ValueError("거점(정점) ID는 공백일 수 없습니다.")
        self.id = cleaned_id
        self.label = self.label.strip() if self.label and self.label.strip() else cleaned_id
        return self


class RoadEdge(BaseModel):
    """두 거점을 양방향으로 연결하는 도로 간선(거리/이동 비용 가중치) 모델"""

    u: str = Field(..., min_length=1, max_length=32, description="출발측 연결 거점 ID")
    v: str = Field(..., min_length=1, max_length=32, description="도착측 연결 거점 ID")
    weight: float = Field(..., gt=0, description="도로 이동 비용 (거리 km 등, 0보다 큰 양수)")
    road_name: Optional[str] = Field(default=None, max_length=64, description="도로 구간명 (선택)")

    @model_validator(mode="after")
    def validate_edge_endpoints(self) -> "RoadEdge":
        """간선 양 끝점 정제, 자기 루프 방지, 유한한 양수 가중치를 검증합니다."""
        self.u = self.u.strip()
        self.v = self.v.strip()
        if not self.u or not self.v:
            raise ValueError("도로 간선의 양 끝 거점 ID는 비어 있을 수 없습니다.")
        if self.u == self.v:
            raise ValueError(f"자기 자신으로 연결되는 도로({self.u} -> {self.v})는 허용되지 않습니다.")
        if math.isnan(self.weight) or math.isinf(self.weight):
            raise ValueError("도로 이동 비용(weight)은 유한한 양수여야 합니다.")
        if self.road_name is not None:
            self.road_name = self.road_name.strip() or None
        return self


class AStarSimulationRequest(BaseModel):
    """A* 최단 경로 탐색 시뮬레이션 요청 모델"""

    nodes: List[RoadNode] = Field(..., min_length=2, max_length=50, description="거점(정점) 목록 (최소 2개)")
    edges: List[RoadEdge] = Field(..., min_length=1, max_length=300, description="도로(간선) 목록 (최소 1개)")
    start_node: str = Field(..., min_length=1, max_length=32, description="출발 거점 ID")
    goal_node: str = Field(..., min_length=1, max_length=32, description="도착 거점 ID")
    heuristic: Literal["euclidean", "manhattan"] = Field(
        default="euclidean",
        description="휴리스틱 거리 함수 (euclidean: 유클리드 거리, manhattan: 맨해튼 거리)",
    )
    heuristic_scale: Optional[float] = Field(
        default=None,
        gt=0,
        le=100,
        description="좌표 거리 -> 비용 단위 환산 계수 (미입력 시 허용 가능성(Admissibility)을 보장하는 자동 스케일 적용)",
    )

    @model_validator(mode="after")
    def validate_graph_integrity(self) -> "AStarSimulationRequest":
        """정점 중복, 간선 참조 정점 존재 여부, 출발/도착 거점 유효성을 검증합니다."""
        seen_ids: Set[str] = set()
        for node in self.nodes:
            if node.id in seen_ids:
                raise ValueError(f"중복된 거점 ID가 존재합니다: '{node.id}'")
            seen_ids.add(node.id)

        for idx, edge in enumerate(self.edges, start=1):
            if edge.u not in seen_ids:
                raise ValueError(f"{idx}번째 도로 간선의 거점 '{edge.u}'가 거점 목록에 존재하지 않습니다.")
            if edge.v not in seen_ids:
                raise ValueError(f"{idx}번째 도로 간선의 거점 '{edge.v}'가 거점 목록에 존재하지 않습니다.")

        self.start_node = self.start_node.strip()
        self.goal_node = self.goal_node.strip()
        if self.start_node not in seen_ids:
            raise ValueError(f"출발 거점 '{self.start_node}'가 거점 목록에 존재하지 않습니다.")
        if self.goal_node not in seen_ids:
            raise ValueError(f"도착 거점 '{self.goal_node}'가 거점 목록에 존재하지 않습니다.")

        if self.heuristic_scale is not None and (math.isnan(self.heuristic_scale) or math.isinf(self.heuristic_scale)):
            raise ValueError("heuristic_scale은 유한한 양수여야 합니다.")

        return self


class EdgeInfo(BaseModel):
    """스냅샷 내 도로 간선 표현 모델"""

    u: str
    v: str
    weight: float
    road_name: Optional[str] = None


class OpenSetEntry(BaseModel):
    """Open Set 우선순위 큐의 단일 후보 정점 정보"""

    node: str
    label: str
    g: float
    h: float
    f: float
    parent: Optional[str] = None


class NodeEvaluationRow(BaseModel):
    """수행 표(Execution Table) 렌더링용 정점별 비용 및 상태 모델"""

    node: str
    label: str
    g: Optional[float] = None
    h: float
    f: Optional[float] = None
    parent: Optional[str] = None
    status: Literal["unvisited", "open", "closed", "current", "path"]


class ComplexityState(BaseModel):
    """단계별 A* 시간 복잡도 O(E log V) 진행 상태 메타데이터"""

    big_o: str = "O(E log V)"
    operations_count: int
    theoretical_ops: int
    progress_pct: float
    open_count: int
    closed_count: int
    total_vertices: int
    edge_count: int
    summary: str


class AStarStepSnapshot(BaseModel):
    """A* 알고리즘의 단일 실행 단계(Step) 전체 상태 스냅샷"""

    step: int
    action: Literal["init", "pop_node", "relax_edge", "skip_edge", "goal_reached", "completed", "no_path"]
    description: str
    current: Optional[str] = None
    active_edge: Optional[EdgeInfo] = None
    open_set: List[OpenSetEntry] = Field(default_factory=list)
    closed_set: List[str] = Field(default_factory=list)
    g_map: Dict[str, Optional[float]] = Field(default_factory=dict)
    h_map: Dict[str, float] = Field(default_factory=dict)
    f_map: Dict[str, Optional[float]] = Field(default_factory=dict)
    parent_map: Dict[str, Optional[str]] = Field(default_factory=dict)
    node_states: Dict[str, Literal["unvisited", "open", "closed", "current", "path"]] = Field(default_factory=dict)
    node_rows: List[NodeEvaluationRow] = Field(default_factory=list)
    candidate_edges: List[EdgeInfo] = Field(default_factory=list)
    path_edges: List[EdgeInfo] = Field(default_factory=list)
    final_path: List[str] = Field(default_factory=list)
    total_cost: Optional[float] = None
    elapsed_ms: float
    step_elapsed_ms: float
    ops: int
    complexity: ComplexityState


class AStarSimulationResponse(BaseModel):
    """A* 최단 경로 탐색 시뮬레이션 최종 응답 모델"""

    success: bool = True
    found: bool
    start_node: str
    goal_node: str
    heuristic: Literal["euclidean", "manhattan"]
    heuristic_scale: float
    node_count: int
    edge_count: int
    final_path: List[str] = Field(default_factory=list)
    path_edges: List[EdgeInfo] = Field(default_factory=list)
    total_cost: Optional[float] = None
    estimated_minutes: Optional[int] = None
    total_steps: int
    total_operations: int
    total_elapsed_ms: float
    nodes: List[RoadNode]
    edges: List[RoadEdge]
    snapshots: List[AStarStepSnapshot]


class GraphPresetInfo(BaseModel):
    """사용자가 선택 시 불러올 수 있는 네비게이션 도로망 프리셋 모델"""

    id: str
    name: str
    description: str
    start_node: str
    goal_node: str
    nodes: List[RoadNode]
    edges: List[RoadEdge]


# ============================================================================
# 2. FastAPI 애플리케이션 및 CORS 미들웨어 설정
# ============================================================================

app = FastAPI(
    title="A* PathFinder Navigation API",
    description="거점 간 최단 경로 탐색과 A* 알고리즘 동작 모형 단계별 스냅샷을 제공하는 FastAPI 서버",
    version="1.0.0",
)

# Google Apps Script 및 로컬 테스트 클라이언트 연동을 위한 CORS 허용 설정
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================================
# 3. 좌표 정규화, 휴리스틱 계산 및 A* 알고리즘 핵심 로직
# ============================================================================


def _ensure_node_coordinates(nodes: List[RoadNode]) -> List[RoadNode]:
    """
    좌표(x, y)가 지정되지 않은 거점에 대해 원형 레이아웃 좌표를 자동 할당합니다.
    휴리스틱 h(n) 계산과 지도 SVG 렌더링이 모든 입력에서 일관되게 동작하도록 보장합니다.
    """
    total = len(nodes)
    center_x, center_y = 500.0, 180.0
    radius_x, radius_y = 350.0, 115.0

    positioned: List[RoadNode] = []
    for idx, node in enumerate(nodes):
        if node.x is not None and node.y is not None:
            positioned.append(node.model_copy())
        else:
            # 12시 방향부터 시계 방향으로 균등 배치
            angle = (2.0 * math.pi * idx / max(total, 1)) - (math.pi / 2.0)
            auto_x = round(center_x + radius_x * math.cos(angle), 2)
            auto_y = round(center_y + radius_y * math.sin(angle), 2)
            positioned.append(
                RoadNode(id=node.id, label=node.label, x=auto_x, y=auto_y)
            )
    return positioned


def _raw_coordinate_distance(
    a: RoadNode,
    b: RoadNode,
    metric: Literal["euclidean", "manhattan"],
) -> float:
    """두 거점 좌표 간의 원시 유클리드 또는 맨해튼 거리를 계산합니다."""
    dx = abs((a.x or 0.0) - (b.x or 0.0))
    dy = abs((a.y or 0.0) - (b.y or 0.0))
    if metric == "manhattan":
        return dx + dy
    return math.hypot(dx, dy)


def _determine_heuristic_scale(
    node_map: Dict[str, RoadNode],
    edges: List[RoadEdge],
    metric: Literal["euclidean", "manhattan"],
    explicit_scale: Optional[float],
) -> float:
    """
    좌표 거리 단위를 도로 간선 가중치(weight) 단위로 변환하는 스케일 계수를 결정합니다.
    - 사용자가 직접 scale을 지정하면 해당 값을 사용합니다.
    - 미지정 시 모든 간선에서 (간선 비용 / 좌표 거리)의 최솟값을 구해 1.0 이하로 클램프하여,
      h(n)이 실제 최단 비용을 과대평가하지 않는 허용적 휴리스틱(Admissible Heuristic)을 보장합니다.
    """
    if explicit_scale is not None:
        return round(float(explicit_scale), 6)

    ratios: List[float] = []
    for edge in edges:
        dist = _raw_coordinate_distance(node_map[edge.u], node_map[edge.v], metric)
        if dist > 1e-6:
            ratios.append(edge.weight / dist)

    if not ratios:
        return 1.0

    # 0으로 떨어지지 않도록 하한선을 두고 허용 가능성을 유지
    admissible_scale = min(1.0, min(ratios))
    return round(max(admissible_scale, 1e-4), 6)


def _compute_heuristic(
    node: RoadNode,
    goal: RoadNode,
    metric: Literal["euclidean", "manhattan"],
    scale: float,
) -> float:
    """목표 거점까지의 추정 비용 h(n)을 계산해 소수점 2자리로 반올림합니다."""
    if node.id == goal.id:
        return 0.0
    return round(_raw_coordinate_distance(node, goal, metric) * scale, 2)


def _build_edge_lookup(edges: List[RoadEdge]) -> Dict[Tuple[str, str], RoadEdge]:
    """무방향 도로망에서 (u, v) 쌍으로 간선 정보를 빠르게 조회하기 위한 룩업 테이블을 구성합니다.
    동일한 두 거점 사이에 중복 간선이 입력된 경우 비용이 더 작은 도로를 유지합니다.
    """
    lookup: Dict[Tuple[str, str], RoadEdge] = {}
    for edge in edges:
        key_ab = (edge.u, edge.v)
        key_ba = (edge.v, edge.u)
        existing = lookup.get(key_ab)
        if existing is None or edge.weight < existing.weight:
            lookup[key_ab] = edge
            lookup[key_ba] = edge
    return lookup


def _backtrack_path(
    target: str,
    start: str,
    parent_map: Dict[str, Optional[str]],
    edge_lookup: Dict[Tuple[str, str], RoadEdge],
) -> Tuple[List[str], List[EdgeInfo]]:
    """
    목표 거점(또는 현재 확장 거점)에서 parent 포인터를 역추적(Backtracking)하여
    출발 거점부터의 경로 정점 리스트와 간선 리스트를 복원합니다.
    """
    path_nodes: List[str] = []
    visited_guard: Set[str] = set()
    cursor: Optional[str] = target

    while cursor is not None and cursor not in visited_guard:
        visited_guard.add(cursor)
        path_nodes.append(cursor)
        if cursor == start:
            break
        cursor = parent_map.get(cursor)

    path_nodes.reverse()
    if not path_nodes or path_nodes[0] != start:
        return [], []

    path_edges: List[EdgeInfo] = []
    for i in range(len(path_nodes) - 1):
        u, v = path_nodes[i], path_nodes[i + 1]
        edge = edge_lookup.get((u, v))
        if edge is not None:
            path_edges.append(
                EdgeInfo(u=u, v=v, weight=round(edge.weight, 4), road_name=edge.road_name)
            )

    return path_nodes, path_edges


def _compute_complexity_state(
    operations_count: int,
    open_count: int,
    closed_count: int,
    total_vertices: int,
    edge_count: int,
) -> ComplexityState:
    """현재 단계까지의 연산 횟수와 O(E log V) 이론 상한 대비 진행 상태를 계산합니다."""
    log_v = max(1.0, math.log2(max(total_vertices, 2)))
    theoretical_ops = max(1, int(math.ceil(max(edge_count, 1) * log_v)))
    progress_pct = round(min(100.0, (closed_count / max(total_vertices, 1)) * 100.0), 1)
    summary = (
        f"O(E log V) 이론 상한 ≈ {theoretical_ops}회 중 {operations_count}회 연산 "
        f"(Closed {closed_count}/{total_vertices} · Open {open_count})"
    )
    return ComplexityState(
        big_o="O(E log V)",
        operations_count=operations_count,
        theoretical_ops=theoretical_ops,
        progress_pct=progress_pct,
        open_count=open_count,
        closed_count=closed_count,
        total_vertices=total_vertices,
        edge_count=edge_count,
        summary=summary,
    )


def _create_snapshot(
    *,
    step_num: int,
    action: Literal["init", "pop_node", "relax_edge", "skip_edge", "goal_reached", "completed", "no_path"],
    description: str,
    nodes: List[RoadNode],
    start_node: str,
    goal_node: str,
    current_node: Optional[str],
    active_edge: Optional[EdgeInfo],
    open_set_ids: Set[str],
    closed_set_list: List[str],
    closed_set_ids: Set[str],
    g_map: Dict[str, float],
    h_map: Dict[str, float],
    f_map: Dict[str, float],
    parent_map: Dict[str, Optional[str]],
    edge_lookup: Dict[Tuple[str, str], RoadEdge],
    final_path: List[str],
    final_path_edges: List[EdgeInfo],
    total_cost: Optional[float],
    operations_count: int,
    edge_count: int,
    algo_start_ns: int,
    prev_step_ns: int,
) -> Tuple[AStarStepSnapshot, int]:
    """
    A* 알고리즘의 현재 시점 메모리 상태(Open/Closed Set, g/h/f 값, parent, 경로, 소요시간, 연산 횟수)를
    단일 스냅샷 객체로 직렬화합니다.
    """
    now_ns = time.perf_counter_ns()
    elapsed_ms = round((now_ns - algo_start_ns) / 1_000_000.0, 4)
    step_elapsed_ms = round((now_ns - prev_step_ns) / 1_000_000.0, 4)

    node_label_map = {n.id: (n.label or n.id) for n in nodes}
    final_path_set = set(final_path)

    # 1) Open Set 우선순위 큐 정렬 목록 구성 (f(n) 오름차순, 동률 시 h(n) 오름차순)
    sorted_open_ids = sorted(
        open_set_ids,
        key=lambda nid: (f_map.get(nid, math.inf), h_map.get(nid, math.inf), nid),
    )
    open_entries: List[OpenSetEntry] = [
        OpenSetEntry(
            node=nid,
            label=node_label_map[nid],
            g=round(g_map[nid], 4),
            h=round(h_map[nid], 4),
            f=round(f_map[nid], 4),
            parent=parent_map.get(nid),
        )
        for nid in sorted_open_ids
        if not math.isinf(g_map.get(nid, math.inf))
    ]

    # 2) Open Set 후보 간선 목록 (parent[v] -> v)
    candidate_edges: List[EdgeInfo] = []
    for nid in sorted_open_ids:
        p = parent_map.get(nid)
        if p is not None:
            edge = edge_lookup.get((p, nid))
            if edge is not None:
                candidate_edges.append(
                    EdgeInfo(u=p, v=nid, weight=round(edge.weight, 4), road_name=edge.road_name)
                )

    # 3) 현재 표시할 경로 간선 (탐색 완료 시 확정 최단 경로, 진행 중에는 current까지 역추적 경로)
    if final_path_edges:
        display_path_edges = final_path_edges
    elif current_node is not None and current_node in g_map and not math.isinf(g_map[current_node]):
        _, display_path_edges = _backtrack_path(current_node, start_node, parent_map, edge_lookup)
    else:
        display_path_edges = []

    # 4) 정점별 g/h/f 직렬화 맵 및 수행 표 행 구성
    g_out: Dict[str, Optional[float]] = {}
    h_out: Dict[str, float] = {}
    f_out: Dict[str, Optional[float]] = {}
    node_states: Dict[str, Literal["unvisited", "open", "closed", "current", "path"]] = {}
    node_rows: List[NodeEvaluationRow] = []

    for node in nodes:
        nid = node.id
        g_val = None if math.isinf(g_map[nid]) else round(g_map[nid], 4)
        h_val = round(h_map[nid], 4)
        f_val = None if math.isinf(f_map[nid]) else round(f_map[nid], 4)

        g_out[nid] = g_val
        h_out[nid] = h_val
        f_out[nid] = f_val

        if nid in final_path_set:
            state: Literal["unvisited", "open", "closed", "current", "path"] = "path"
        elif current_node == nid:
            state = "current"
        elif nid in closed_set_ids:
            state = "closed"
        elif nid in open_set_ids:
            state = "open"
        else:
            state = "unvisited"

        node_states[nid] = state
        node_rows.append(
            NodeEvaluationRow(
                node=nid,
                label=node.label or nid,
                g=g_val,
                h=h_val,
                f=f_val,
                parent=parent_map.get(nid),
                status=state,
            )
        )

    complexity = _compute_complexity_state(
        operations_count=operations_count,
        open_count=len(open_entries),
        closed_count=len(closed_set_ids),
        total_vertices=len(nodes),
        edge_count=edge_count,
    )

    snapshot = AStarStepSnapshot(
        step=step_num,
        action=action,
        description=description,
        current=current_node,
        active_edge=active_edge,
        open_set=open_entries,
        closed_set=list(closed_set_list),
        g_map=g_out,
        h_map=h_out,
        f_map=f_out,
        parent_map=dict(parent_map),
        node_states=node_states,
        node_rows=node_rows,
        candidate_edges=candidate_edges,
        path_edges=display_path_edges,
        final_path=list(final_path),
        total_cost=round(total_cost, 4) if total_cost is not None else None,
        elapsed_ms=elapsed_ms,
        step_elapsed_ms=step_elapsed_ms,
        ops=operations_count,
        complexity=complexity,
    )
    return snapshot, now_ns


def run_astar_search(request: AStarSimulationRequest) -> AStarSimulationResponse:
    """
    A* 알고리즘을 실행하여 출발 거점에서 도착 거점까지의 최단 경로를 탐색하고,
    각 단계별 Open/Closed Set, g/h/f 값, parent, 역추적 경로 및 성능 메타데이터를 생성합니다.
    """
    algo_start_ns = time.perf_counter_ns()
    prev_step_ns = algo_start_ns

    # 1) 거점 좌표 보완 및 그래프 인접 리스트 구성
    positioned_nodes = _ensure_node_coordinates(request.nodes)
    node_map: Dict[str, RoadNode] = {n.id: n for n in positioned_nodes}
    start_node = request.start_node
    goal_node = request.goal_node
    goal_obj = node_map[goal_node]

    edge_lookup = _build_edge_lookup(request.edges)
    adjacency: Dict[str, List[Tuple[str, float, Optional[str]]]] = {n.id: [] for n in positioned_nodes}
    for (u, v), edge in edge_lookup.items():
        adjacency[u].append((v, edge.weight, edge.road_name))
    # 일관된 탐색 순서를 위해 이웃 거점 ID 오름차순 정렬
    for nid in adjacency:
        adjacency[nid].sort(key=lambda item: item[0])

    # 2) 휴리스틱 스케일 결정 및 모든 정점의 h(n) 사전 계산
    scale = _determine_heuristic_scale(node_map, request.edges, request.heuristic, request.heuristic_scale)
    h_map: Dict[str, float] = {
        n.id: _compute_heuristic(n, goal_obj, request.heuristic, scale)
        for n in positioned_nodes
    }

    # 3) g(n), f(n), parent, Open Set / Closed Set 초기화
    g_map: Dict[str, float] = {n.id: math.inf for n in positioned_nodes}
    f_map: Dict[str, float] = {n.id: math.inf for n in positioned_nodes}
    parent_map: Dict[str, Optional[str]] = {n.id: None for n in positioned_nodes}

    g_map[start_node] = 0.0
    f_map[start_node] = h_map[start_node]

    # 우선순위 큐 항목: (f(n), h(n), tie_seq, node_id)
    tie_counter = 0
    open_heap: List[Tuple[float, float, int, str]] = []
    heapq.heappush(open_heap, (f_map[start_node], h_map[start_node], tie_counter, start_node))
    open_set_ids: Set[str] = {start_node}
    closed_set_ids: Set[str] = set()
    closed_set_list: List[str] = []

    operations_count = 1  # 초기 시작 정점 Open Set push 연산
    snapshots: List[AStarStepSnapshot] = []
    step_counter = 0

    metric_label = "유클리드" if request.heuristic == "euclidean" else "맨해튼"
    init_snap, prev_step_ns = _create_snapshot(
        step_num=step_counter,
        action="init",
        description=(
            f"A* 탐색 초기화: 출발 거점 '{start_node}'의 g=0, h={h_map[start_node]}({metric_label} 거리), "
            f"f={f_map[start_node]}으로 설정해 Open Set 우선순위 큐에 삽입합니다."
        ),
        nodes=positioned_nodes,
        start_node=start_node,
        goal_node=goal_node,
        current_node=None,
        active_edge=None,
        open_set_ids=open_set_ids,
        closed_set_list=closed_set_list,
        closed_set_ids=closed_set_ids,
        g_map=g_map,
        h_map=h_map,
        f_map=f_map,
        parent_map=parent_map,
        edge_lookup=edge_lookup,
        final_path=[],
        final_path_edges=[],
        total_cost=None,
        operations_count=operations_count,
        edge_count=len(request.edges),
        algo_start_ns=algo_start_ns,
        prev_step_ns=prev_step_ns,
    )
    snapshots.append(init_snap)
    step_counter += 1

    found = False
    final_path: List[str] = []
    final_path_edges: List[EdgeInfo] = []
    final_total_cost: Optional[float] = None

    # 4) A* 메인 탐색 루프: Open Set에서 최소 f(n) 정점을 반복 확장
    while open_heap:
        curr_f, _, _, current = heapq.heappop(open_heap)
        operations_count += 1  # 우선순위 큐 pop 연산

        # 이미 더 나은 경로로 확정(Closed)되었거나 구버전 f 값인 힙 엔트리는 건너뜀
        if current in closed_set_ids or curr_f > f_map[current] + 1e-9:
            continue

        open_set_ids.discard(current)
        closed_set_ids.add(current)
        closed_set_list.append(current)

        # 목표 거점(goal) 도달 여부 확인 -> 도달 시 부모 포인터 역추적으로 최단 경로 확정
        if current == goal_node:
            found = True
            final_total_cost = round(g_map[current], 4)
            final_path, final_path_edges = _backtrack_path(goal_node, start_node, parent_map, edge_lookup)
            operations_count += len(final_path)

            goal_snap, prev_step_ns = _create_snapshot(
                step_num=step_counter,
                action="goal_reached",
                description=(
                    f"목표 거점 '{goal_node}' 선택 (f={round(f_map[current], 2)}, g={round(g_map[current], 2)})! "
                    f"부모 포인터 역추적(Backtracking)으로 최단 경로 {' → '.join(final_path)} (총 비용 {final_total_cost})를 확정했습니다."
                ),
                nodes=positioned_nodes,
                start_node=start_node,
                goal_node=goal_node,
                current_node=current,
                active_edge=None,
                open_set_ids=open_set_ids,
                closed_set_list=closed_set_list,
                closed_set_ids=closed_set_ids,
                g_map=g_map,
                h_map=h_map,
                f_map=f_map,
                parent_map=parent_map,
                edge_lookup=edge_lookup,
                final_path=final_path,
                final_path_edges=final_path_edges,
                total_cost=final_total_cost,
                operations_count=operations_count,
                edge_count=len(request.edges),
                algo_start_ns=algo_start_ns,
                prev_step_ns=prev_step_ns,
            )
            snapshots.append(goal_snap)
            step_counter += 1
            break

        # 현재 정점 확장(Closed Set 편입) 스냅샷 기록
        pop_snap, prev_step_ns = _create_snapshot(
            step_num=step_counter,
            action="pop_node",
            description=(
                f"Open Set에서 최소 f(n) 정점 '{current}' 선택 "
                f"(g={round(g_map[current], 2)}, h={round(h_map[current], 2)}, f={round(f_map[current], 2)}) → Closed Set 확정 후 인접 도로를 탐색합니다."
            ),
            nodes=positioned_nodes,
            start_node=start_node,
            goal_node=goal_node,
            current_node=current,
            active_edge=None,
            open_set_ids=open_set_ids,
            closed_set_list=closed_set_list,
            closed_set_ids=closed_set_ids,
            g_map=g_map,
            h_map=h_map,
            f_map=f_map,
            parent_map=parent_map,
            edge_lookup=edge_lookup,
            final_path=[],
            final_path_edges=[],
            total_cost=round(g_map[current], 4),
            operations_count=operations_count,
            edge_count=len(request.edges),
            algo_start_ns=algo_start_ns,
            prev_step_ns=prev_step_ns,
        )
        snapshots.append(pop_snap)
        step_counter += 1

        # 5) 현재 정점의 인접 거점(이웃 도로) 비용 완화(Relaxation) 검사
        for neighbor, weight, road_name in adjacency[current]:
            operations_count += 1  # 인접 간선 검사 연산

            if neighbor in closed_set_ids:
                continue

            eval_edge = EdgeInfo(u=current, v=neighbor, weight=round(weight, 4), road_name=road_name)
            tentative_g = g_map[current] + weight

            if tentative_g + 1e-9 < g_map[neighbor]:
                # 더 짧은 경로 발견 -> g, f, parent 갱신 및 Open Set 반영
                prev_g_text = "∞" if math.isinf(g_map[neighbor]) else str(round(g_map[neighbor], 2))
                g_map[neighbor] = tentative_g
                f_map[neighbor] = tentative_g + h_map[neighbor]
                parent_map[neighbor] = current
                open_set_ids.add(neighbor)

                tie_counter += 1
                heapq.heappush(open_heap, (f_map[neighbor], h_map[neighbor], tie_counter, neighbor))
                operations_count += 1  # 우선순위 큐 push 연산

                relax_snap, prev_step_ns = _create_snapshot(
                    step_num=step_counter,
                    action="relax_edge",
                    description=(
                        f"도로 ({current} → {neighbor}, 비용 {round(weight, 2)}) 평가: "
                        f"g({neighbor})가 {prev_g_text}에서 {round(tentative_g, 2)}로 개선되어 "
                        f"f={round(f_map[neighbor], 2)} (h={round(h_map[neighbor], 2)})로 Open Set을 갱신합니다."
                    ),
                    nodes=positioned_nodes,
                    start_node=start_node,
                    goal_node=goal_node,
                    current_node=current,
                    active_edge=eval_edge,
                    open_set_ids=open_set_ids,
                    closed_set_list=closed_set_list,
                    closed_set_ids=closed_set_ids,
                    g_map=g_map,
                    h_map=h_map,
                    f_map=f_map,
                    parent_map=parent_map,
                    edge_lookup=edge_lookup,
                    final_path=[],
                    final_path_edges=[],
                    total_cost=round(g_map[current], 4),
                    operations_count=operations_count,
                    edge_count=len(request.edges),
                    algo_start_ns=algo_start_ns,
                    prev_step_ns=prev_step_ns,
                )
                snapshots.append(relax_snap)
                step_counter += 1
            else:
                # 기존 경로가 더 짧거나 동일하므로 갱신 생략
                skip_snap, prev_step_ns = _create_snapshot(
                    step_num=step_counter,
                    action="skip_edge",
                    description=(
                        f"도로 ({current} → {neighbor}, 비용 {round(weight, 2)}) 평가: "
                        f"새 비용 {round(tentative_g, 2)} ≥ 기존 g({neighbor})={round(g_map[neighbor], 2)} 이므로 기존 경로(부모: {parent_map[neighbor]})를 유지합니다."
                    ),
                    nodes=positioned_nodes,
                    start_node=start_node,
                    goal_node=goal_node,
                    current_node=current,
                    active_edge=eval_edge,
                    open_set_ids=open_set_ids,
                    closed_set_list=closed_set_list,
                    closed_set_ids=closed_set_ids,
                    g_map=g_map,
                    h_map=h_map,
                    f_map=f_map,
                    parent_map=parent_map,
                    edge_lookup=edge_lookup,
                    final_path=[],
                    final_path_edges=[],
                    total_cost=round(g_map[current], 4),
                    operations_count=operations_count,
                    edge_count=len(request.edges),
                    algo_start_ns=algo_start_ns,
                    prev_step_ns=prev_step_ns,
                )
                snapshots.append(skip_snap)
                step_counter += 1

    # 6) 최종 완료 / 경로 미발견 스냅샷 생성
    if found:
        final_action: Literal["completed", "no_path"] = "completed"
        final_desc = (
            f"A* 최단 경로 탐색 완료: '{start_node}' → '{goal_node}' 최적 경로 "
            f"[{' → '.join(final_path)}], 총 비용 {final_total_cost}."
        )
    else:
        final_action = "no_path"
        final_desc = (
            f"탐색 종료: Open Set이 비어 '{start_node}'에서 '{goal_node}'로 연결되는 도로 경로를 찾을 수 없습니다."
        )

    final_snap, _ = _create_snapshot(
        step_num=step_counter,
        action=final_action,
        description=final_desc,
        nodes=positioned_nodes,
        start_node=start_node,
        goal_node=goal_node,
        current_node=goal_node if found else None,
        active_edge=None,
        open_set_ids=open_set_ids,
        closed_set_list=closed_set_list,
        closed_set_ids=closed_set_ids,
        g_map=g_map,
        h_map=h_map,
        f_map=f_map,
        parent_map=parent_map,
        edge_lookup=edge_lookup,
        final_path=final_path,
        final_path_edges=final_path_edges,
        total_cost=final_total_cost,
        operations_count=operations_count,
        edge_count=len(request.edges),
        algo_start_ns=algo_start_ns,
        prev_step_ns=prev_step_ns,
    )
    snapshots.append(final_snap)

    # 도심 평균 시속 약 25km/h 기준 예상 소요 시간(분) 산출
    estimated_minutes = (
        max(1, int(round((final_total_cost / 25.0) * 60.0)))
        if found and final_total_cost is not None
        else None
    )

    return AStarSimulationResponse(
        success=True,
        found=found,
        start_node=start_node,
        goal_node=goal_node,
        heuristic=request.heuristic,
        heuristic_scale=scale,
        node_count=len(positioned_nodes),
        edge_count=len(request.edges),
        final_path=final_path,
        path_edges=final_path_edges,
        total_cost=final_total_cost,
        estimated_minutes=estimated_minutes,
        total_steps=len(snapshots),
        total_operations=operations_count,
        total_elapsed_ms=final_snap.elapsed_ms,
        nodes=positioned_nodes,
        edges=request.edges,
        snapshots=snapshots,
    )


def _get_builtin_presets() -> List[GraphPresetInfo]:
    """사용자가 요청 시 입력 폼에 채워 넣을 수 있는 네비게이션 도로망 예시 프리셋 목록"""
    return [
        GraphPresetInfo(
            id="gangnam_jamsil_8",
            name="서울 강남-잠실권 도로망 (8개 교차로)",
            description="Stitch Pathfinder Studio 기준 강남역(A)~잠실종합운동장(H) 8개 거점 도로망",
            start_node="A",
            goal_node="H",
            nodes=[
                RoadNode(id="A", label="강남역 교차로", x=110, y=120),
                RoadNode(id="B", label="역삼역 사거리", x=270, y=230),
                RoadNode(id="C", label="선릉역 교차로", x=340, y=85),
                RoadNode(id="D", label="삼성역 테헤란로", x=660, y=160),
                RoadNode(id="E", label="양재역 환승센터", x=250, y=280),
                RoadNode(id="F", label="도곡역 교차로", x=460, y=240),
                RoadNode(id="G", label="종합운동장 북문", x=760, y=95),
                RoadNode(id="H", label="잠실종합운동장", x=890, y=165),
            ],
            edges=[
                RoadEdge(u="A", v="C", weight=2.1, road_name="테헤란로(서)"),
                RoadEdge(u="C", v="D", weight=2.4, road_name="테헤란로(동)"),
                RoadEdge(u="D", v="G", weight=1.9, road_name="영동대로"),
                RoadEdge(u="G", v="H", weight=2.2, road_name="올림픽로"),
                RoadEdge(u="A", v="B", weight=1.8, road_name="역삼로"),
                RoadEdge(u="A", v="E", weight=2.5, road_name="강남대로"),
                RoadEdge(u="B", v="C", weight=2.2, road_name="언주로"),
                RoadEdge(u="B", v="F", weight=2.0, road_name="논현로"),
                RoadEdge(u="E", v="F", weight=2.1, road_name="남부순환로"),
                RoadEdge(u="F", v="D", weight=2.3, road_name="삼성로"),
                RoadEdge(u="F", v="H", weight=5.0, road_name="탄천동로"),
            ],
        ),
        GraphPresetInfo(
            id="pangyo_seoul_7",
            name="강남-판교 광역 교차로망 (7개 거점)",
            description="강남역에서 판교 테크노밸리까지 광역 간선도로 비교용 네트워크",
            start_node="A",
            goal_node="G",
            nodes=[
                RoadNode(id="A", label="강남역 사거리", x=120, y=165),
                RoadNode(id="B", label="양재 IC", x=275, y=275),
                RoadNode(id="C", label="선릉역 사거리", x=335, y=80),
                RoadNode(id="D", label="수서 분기점", x=545, y=155),
                RoadNode(id="E", label="모란역 사거리", x=715, y=85),
                RoadNode(id="F", label="정자역 교차로", x=680, y=280),
                RoadNode(id="G", label="판교 테크노밸리", x=880, y=190),
            ],
            edges=[
                RoadEdge(u="A", v="B", weight=2.4, road_name="강남대로"),
                RoadEdge(u="A", v="C", weight=2.0, road_name="테헤란로"),
                RoadEdge(u="B", v="C", weight=1.9, road_name="언주로"),
                RoadEdge(u="B", v="D", weight=4.1, road_name="양재대로"),
                RoadEdge(u="B", v="F", weight=7.4, road_name="경부고속도로"),
                RoadEdge(u="C", v="D", weight=3.5, road_name="삼성로"),
                RoadEdge(u="D", v="E", weight=3.8, road_name="송파대로"),
                RoadEdge(u="D", v="G", weight=4.9, road_name="대왕판교로"),
                RoadEdge(u="E", v="G", weight=4.0, road_name="분당수서로"),
                RoadEdge(u="F", v="G", weight=2.6, road_name="분당내곡로"),
            ],
        ),
    ]


# ============================================================================
# 4. FastAPI HTTP 엔드포인트 정의
# ============================================================================


@app.get("/", summary="루트 상태 확인")
@app.get("/health", summary="GAS 연결 확인 및 Cloud Run 헬스체크")
def health_check() -> Dict[str, Any]:
    """GAS 웹앱과 Cloud Run 배포 상태를 점검하는 헬스체크 엔드포인트입니다."""
    return {
        "status": "healthy",
        "service": "asharpalgo-astar-navigation-api",
        "version": "1.0.0",
        "algorithm": "A* (A-Star) Shortest Path Search (Min-Heap + Admissible Heuristic)",
        "time_complexity": "O(E log V)",
        "heuristics": ["euclidean", "manhattan"],
        "gemini_api_key_configured": bool(os.environ.get("GEMINI_API_KEY")),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/astar/presets", response_model=List[GraphPresetInfo], summary="선택형 네비게이션 도로망 프리셋 목록")
def get_astar_presets() -> List[GraphPresetInfo]:
    """사용자가 명시적으로 '예시 도로망 불러오기'를 클릭했을 때 사용하는 프리셋 목록을 반환합니다."""
    return _get_builtin_presets()


@app.post(
    "/astar/simulate",
    response_model=AStarSimulationResponse,
    summary="A* 최단 경로 탐색 및 단계별 동작 모형 스냅샷 생성",
)
@app.post(
    "/simulate",
    response_model=AStarSimulationResponse,
    summary="A* 시뮬레이션 별칭 엔드포인트",
)
def simulate_astar(request: AStarSimulationRequest) -> AStarSimulationResponse:
    """
    클라이언트로부터 전달받은 도로망 거점·간선·출발/도착 거점·휴리스틱 설정을 검증한 뒤,
    A* 알고리즘을 실행해 단계별 스냅샷과 최단 경로 역추적 결과를 반환합니다.
    """
    try:
        return run_astar_search(request)
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"A* 알고리즘 시뮬레이션 중 서버 오류가 발생했습니다: {exc}",
        )


if __name__ == "__main__":
    # Cloud Run 환경 변수 PORT(기본값 8080)에 맞춰 서버 실행
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)

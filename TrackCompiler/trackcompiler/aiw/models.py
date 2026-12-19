from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class Position:
    x: float
    y: float
    z: float


@dataclass
class Orientation:
    x: float
    y: float
    z: float


@dataclass
class GridSpot:
    index: int
    position: Position
    orientation: Orientation


@dataclass
class RollingStart:
    race_type: str
    distance_behind_grid: float
    distance_between_rows: float
    cars_in_row: int
    start_speed: float
    max_speed: float


@dataclass
class TeleportSpot:
    index: int
    position: Position
    orientation: Orientation


@dataclass
class PitSpot:
    team_index: int
    left_handed: bool
    position: Position
    orientation: Orientation
    garage_positions: List[Position]
    garage_orientations: List[Orientation]


@dataclass
class Waypoint:
    index: int
    position: Position
    perpendicular: Orientation
    width: Tuple[float, float]  # road left, road right
    dwidth: Tuple[float, float]  # collision left, collision right
    path: Tuple[float, float]  # dry line lateral offset, wet line lateral offset
    galpha: float  # race groove darkness
    score: Tuple[int, float]  # sector, lap distance
    groove_lat: float  # groove offset from line
    event: Tuple[float, int, float]  # corner speed mult, special event, special event data
    branch_id: int  # 0=main path, 1=pitlane, 2+=alternate racing lines
    bitfields: int
    corner_type: int
    corner_state: int
    wp_ptrs: Tuple[int, int, int, int]  # prev_wp, next_wp, alt_next, branch_merge
    dry2: float = 0.0  # secondary dry line lateral offset
    dry3: float = 0.0  # yield / blue-flag line lateral offset


@dataclass
class TrackFeatures:
    waypoint_span: float
    pitlanes: int
    starting_grid: int
    pit_spots: int
    garage_spots: int
    clipping_points: int
    drift_version: int
    corner_marker_version: int
    track_difficulty: float
    oval: bool
    rallycross: bool
    ice_track: bool
    ice_track_solo: bool
    narrow_track: bool
    race_start_disabled: float
    ai_late_braking_fraction: float
    ai_setup_gearing: float
    ai_setup_downforce: float
    ai_setup_balance: float
    anticipation_dist_min: float
    anticipation_dist_off_road: float
    anticipation_dist_wall: float


@dataclass
class WaypointMetadata:
    trackstate: int
    times: Tuple[float, float]
    number_waypoints: int
    lap_length: float
    sector_1_length: float
    sector_2_length: float
    fuel_use: float
    groove_width: float
    groove_width_wet: float
    intermediate_fog_level: float
    intermediate_fog_planes: Tuple[float, float]
    rainy_fog_planes: Tuple[float, float]
    intermediate_fog_color: Tuple[float, float, float]
    rainy_fog_color: Tuple[float, float, float]
    fog_density: Tuple[float, float]
    rainy_darkness: Tuple[float, float]
    garage_depth: float
    pit_stop_space_front: float
    pit_stop_space_back: float
    pit_stop_join_in: float
    pit_stop_join_out: float
    use_line_blend_speed: int
    pit_extensions_start: int = -1
    pit_extensions_end: int = -1
    times_dry2: Optional[float] = None
    times_dry3: Optional[float] = None


@dataclass
class TrackData:
    features: TrackFeatures
    grid_spots: List[GridSpot]
    rolling_starts: List[RollingStart]
    teleport_spots: List[TeleportSpot]
    pit_spots: List[PitSpot]
    waypoints: List[Waypoint]
    waypoint_metadata: WaypointMetadata
    emit_dry2: bool = False
    emit_dry3: bool = False

from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class DescribeRequest(_message.Message):
    __slots__ = ("scenario",)
    SCENARIO_FIELD_NUMBER: _ClassVar[int]
    scenario: str
    def __init__(self, scenario: _Optional[str] = ...) -> None: ...

class InitialRequest(_message.Message):
    __slots__ = ("scenario",)
    SCENARIO_FIELD_NUMBER: _ClassVar[int]
    scenario: str
    def __init__(self, scenario: _Optional[str] = ...) -> None: ...

class Scenario(_message.Message):
    __slots__ = ("id", "epoch", "horizon_s", "satellites", "tasks")
    ID_FIELD_NUMBER: _ClassVar[int]
    EPOCH_FIELD_NUMBER: _ClassVar[int]
    HORIZON_S_FIELD_NUMBER: _ClassVar[int]
    SATELLITES_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    id: str
    epoch: str
    horizon_s: int
    satellites: _containers.RepeatedCompositeFieldContainer[Satellite]
    tasks: _containers.RepeatedCompositeFieldContainer[Task]
    def __init__(self, id: _Optional[str] = ..., epoch: _Optional[str] = ..., horizon_s: _Optional[int] = ..., satellites: _Optional[_Iterable[_Union[Satellite, _Mapping]]] = ..., tasks: _Optional[_Iterable[_Union[Task, _Mapping]]] = ...) -> None: ...

class Satellite(_message.Message):
    __slots__ = ("id", "agile", "semi_major_axis_km", "eccentricity", "inclination_deg", "raan_deg", "arg_perigee_deg", "mean_anomaly_deg")
    ID_FIELD_NUMBER: _ClassVar[int]
    AGILE_FIELD_NUMBER: _ClassVar[int]
    SEMI_MAJOR_AXIS_KM_FIELD_NUMBER: _ClassVar[int]
    ECCENTRICITY_FIELD_NUMBER: _ClassVar[int]
    INCLINATION_DEG_FIELD_NUMBER: _ClassVar[int]
    RAAN_DEG_FIELD_NUMBER: _ClassVar[int]
    ARG_PERIGEE_DEG_FIELD_NUMBER: _ClassVar[int]
    MEAN_ANOMALY_DEG_FIELD_NUMBER: _ClassVar[int]
    id: str
    agile: bool
    semi_major_axis_km: float
    eccentricity: float
    inclination_deg: float
    raan_deg: float
    arg_perigee_deg: float
    mean_anomaly_deg: float
    def __init__(self, id: _Optional[str] = ..., agile: _Optional[bool] = ..., semi_major_axis_km: _Optional[float] = ..., eccentricity: _Optional[float] = ..., inclination_deg: _Optional[float] = ..., raan_deg: _Optional[float] = ..., arg_perigee_deg: _Optional[float] = ..., mean_anomaly_deg: _Optional[float] = ...) -> None: ...

class Task(_message.Message):
    __slots__ = ("id", "latitude", "longitude", "priority", "duration_s", "urgent_pool", "windows")
    ID_FIELD_NUMBER: _ClassVar[int]
    LATITUDE_FIELD_NUMBER: _ClassVar[int]
    LONGITUDE_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    DURATION_S_FIELD_NUMBER: _ClassVar[int]
    URGENT_POOL_FIELD_NUMBER: _ClassVar[int]
    WINDOWS_FIELD_NUMBER: _ClassVar[int]
    id: str
    latitude: float
    longitude: float
    priority: float
    duration_s: int
    urgent_pool: bool
    windows: int
    def __init__(self, id: _Optional[str] = ..., latitude: _Optional[float] = ..., longitude: _Optional[float] = ..., priority: _Optional[float] = ..., duration_s: _Optional[int] = ..., urgent_pool: _Optional[bool] = ..., windows: _Optional[int] = ...) -> None: ...

class Snapshot(_message.Message):
    __slots__ = ("scenario", "version", "now_s", "tasks", "windows", "starts", "outages", "arrivals", "clouded", "derated", "satellites", "ends", "priorities")
    class ArrivalsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: int
        value: int
        def __init__(self, key: _Optional[int] = ..., value: _Optional[int] = ...) -> None: ...
    class PrioritiesEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: int
        value: float
        def __init__(self, key: _Optional[int] = ..., value: _Optional[float] = ...) -> None: ...
    SCENARIO_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    NOW_S_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    WINDOWS_FIELD_NUMBER: _ClassVar[int]
    STARTS_FIELD_NUMBER: _ClassVar[int]
    OUTAGES_FIELD_NUMBER: _ClassVar[int]
    ARRIVALS_FIELD_NUMBER: _ClassVar[int]
    CLOUDED_FIELD_NUMBER: _ClassVar[int]
    DERATED_FIELD_NUMBER: _ClassVar[int]
    SATELLITES_FIELD_NUMBER: _ClassVar[int]
    ENDS_FIELD_NUMBER: _ClassVar[int]
    PRIORITIES_FIELD_NUMBER: _ClassVar[int]
    scenario: str
    version: int
    now_s: int
    tasks: _containers.RepeatedScalarFieldContainer[int]
    windows: _containers.RepeatedScalarFieldContainer[int]
    starts: _containers.RepeatedScalarFieldContainer[int]
    outages: _containers.RepeatedCompositeFieldContainer[OutageSpan]
    arrivals: _containers.ScalarMap[int, int]
    clouded: _containers.RepeatedScalarFieldContainer[int]
    derated: _containers.RepeatedCompositeFieldContainer[Derating]
    satellites: _containers.RepeatedScalarFieldContainer[int]
    ends: _containers.RepeatedScalarFieldContainer[int]
    priorities: _containers.ScalarMap[int, float]
    def __init__(self, scenario: _Optional[str] = ..., version: _Optional[int] = ..., now_s: _Optional[int] = ..., tasks: _Optional[_Iterable[int]] = ..., windows: _Optional[_Iterable[int]] = ..., starts: _Optional[_Iterable[int]] = ..., outages: _Optional[_Iterable[_Union[OutageSpan, _Mapping]]] = ..., arrivals: _Optional[_Mapping[int, int]] = ..., clouded: _Optional[_Iterable[int]] = ..., derated: _Optional[_Iterable[_Union[Derating, _Mapping]]] = ..., satellites: _Optional[_Iterable[int]] = ..., ends: _Optional[_Iterable[int]] = ..., priorities: _Optional[_Mapping[int, float]] = ...) -> None: ...

class OutageSpan(_message.Message):
    __slots__ = ("satellite", "from_s", "until_s")
    SATELLITE_FIELD_NUMBER: _ClassVar[int]
    FROM_S_FIELD_NUMBER: _ClassVar[int]
    UNTIL_S_FIELD_NUMBER: _ClassVar[int]
    satellite: int
    from_s: int
    until_s: int
    def __init__(self, satellite: _Optional[int] = ..., from_s: _Optional[int] = ..., until_s: _Optional[int] = ...) -> None: ...

class Derating(_message.Message):
    __slots__ = ("satellite", "first_orbit", "factor")
    SATELLITE_FIELD_NUMBER: _ClassVar[int]
    FIRST_ORBIT_FIELD_NUMBER: _ClassVar[int]
    FACTOR_FIELD_NUMBER: _ClassVar[int]
    satellite: int
    first_orbit: int
    factor: float
    def __init__(self, satellite: _Optional[int] = ..., first_orbit: _Optional[int] = ..., factor: _Optional[float] = ...) -> None: ...

class Event(_message.Message):
    __slots__ = ("id", "time_s", "outage", "urgent", "cloud", "degradation", "priority")
    ID_FIELD_NUMBER: _ClassVar[int]
    TIME_S_FIELD_NUMBER: _ClassVar[int]
    OUTAGE_FIELD_NUMBER: _ClassVar[int]
    URGENT_FIELD_NUMBER: _ClassVar[int]
    CLOUD_FIELD_NUMBER: _ClassVar[int]
    DEGRADATION_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    id: str
    time_s: int
    outage: Outage
    urgent: UrgentRequest
    cloud: CloudReveal
    degradation: Degradation
    priority: PriorityChange
    def __init__(self, id: _Optional[str] = ..., time_s: _Optional[int] = ..., outage: _Optional[_Union[Outage, _Mapping]] = ..., urgent: _Optional[_Union[UrgentRequest, _Mapping]] = ..., cloud: _Optional[_Union[CloudReveal, _Mapping]] = ..., degradation: _Optional[_Union[Degradation, _Mapping]] = ..., priority: _Optional[_Union[PriorityChange, _Mapping]] = ...) -> None: ...

class Outage(_message.Message):
    __slots__ = ("satellites", "until_s")
    SATELLITES_FIELD_NUMBER: _ClassVar[int]
    UNTIL_S_FIELD_NUMBER: _ClassVar[int]
    satellites: _containers.RepeatedScalarFieldContainer[str]
    until_s: int
    def __init__(self, satellites: _Optional[_Iterable[str]] = ..., until_s: _Optional[int] = ...) -> None: ...

class UrgentRequest(_message.Message):
    __slots__ = ("tasks",)
    TASKS_FIELD_NUMBER: _ClassVar[int]
    tasks: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, tasks: _Optional[_Iterable[str]] = ...) -> None: ...

class CloudReveal(_message.Message):
    __slots__ = ("windows",)
    WINDOWS_FIELD_NUMBER: _ClassVar[int]
    windows: _containers.RepeatedScalarFieldContainer[int]
    def __init__(self, windows: _Optional[_Iterable[int]] = ...) -> None: ...

class Degradation(_message.Message):
    __slots__ = ("satellite", "factor")
    SATELLITE_FIELD_NUMBER: _ClassVar[int]
    FACTOR_FIELD_NUMBER: _ClassVar[int]
    satellite: str
    factor: float
    def __init__(self, satellite: _Optional[str] = ..., factor: _Optional[float] = ...) -> None: ...

class PriorityChange(_message.Message):
    __slots__ = ("task", "priority")
    TASK_FIELD_NUMBER: _ClassVar[int]
    PRIORITY_FIELD_NUMBER: _ClassVar[int]
    task: str
    priority: float
    def __init__(self, task: _Optional[str] = ..., priority: _Optional[float] = ...) -> None: ...

class ReplanRequest(_message.Message):
    __slots__ = ("snapshot", "event", "validate")
    SNAPSHOT_FIELD_NUMBER: _ClassVar[int]
    EVENT_FIELD_NUMBER: _ClassVar[int]
    VALIDATE_FIELD_NUMBER: _ClassVar[int]
    snapshot: Snapshot
    event: Event
    validate: bool
    def __init__(self, snapshot: _Optional[_Union[Snapshot, _Mapping]] = ..., event: _Optional[_Union[Event, _Mapping]] = ..., validate: _Optional[bool] = ...) -> None: ...

class ReplanReply(_message.Message):
    __slots__ = ("snapshot", "base_version", "event", "changes", "objective_before", "objective_after", "solver_ms", "violations")
    SNAPSHOT_FIELD_NUMBER: _ClassVar[int]
    BASE_VERSION_FIELD_NUMBER: _ClassVar[int]
    EVENT_FIELD_NUMBER: _ClassVar[int]
    CHANGES_FIELD_NUMBER: _ClassVar[int]
    OBJECTIVE_BEFORE_FIELD_NUMBER: _ClassVar[int]
    OBJECTIVE_AFTER_FIELD_NUMBER: _ClassVar[int]
    SOLVER_MS_FIELD_NUMBER: _ClassVar[int]
    VIOLATIONS_FIELD_NUMBER: _ClassVar[int]
    snapshot: Snapshot
    base_version: int
    event: str
    changes: _containers.RepeatedCompositeFieldContainer[Change]
    objective_before: float
    objective_after: float
    solver_ms: float
    violations: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, snapshot: _Optional[_Union[Snapshot, _Mapping]] = ..., base_version: _Optional[int] = ..., event: _Optional[str] = ..., changes: _Optional[_Iterable[_Union[Change, _Mapping]]] = ..., objective_before: _Optional[float] = ..., objective_after: _Optional[float] = ..., solver_ms: _Optional[float] = ..., violations: _Optional[_Iterable[str]] = ...) -> None: ...

class Slot(_message.Message):
    __slots__ = ("satellite", "start_s", "end_s")
    SATELLITE_FIELD_NUMBER: _ClassVar[int]
    START_S_FIELD_NUMBER: _ClassVar[int]
    END_S_FIELD_NUMBER: _ClassVar[int]
    satellite: str
    start_s: int
    end_s: int
    def __init__(self, satellite: _Optional[str] = ..., start_s: _Optional[int] = ..., end_s: _Optional[int] = ...) -> None: ...

class Change(_message.Message):
    __slots__ = ("task", "kind", "before", "after", "reason")
    TASK_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    BEFORE_FIELD_NUMBER: _ClassVar[int]
    AFTER_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    task: str
    kind: str
    before: Slot
    after: Slot
    reason: str
    def __init__(self, task: _Optional[str] = ..., kind: _Optional[str] = ..., before: _Optional[_Union[Slot, _Mapping]] = ..., after: _Optional[_Union[Slot, _Mapping]] = ..., reason: _Optional[str] = ...) -> None: ...

class FleetStateReply(_message.Message):
    __slots__ = ("satellites",)
    SATELLITES_FIELD_NUMBER: _ClassVar[int]
    satellites: _containers.RepeatedCompositeFieldContainer[SatelliteState]
    def __init__(self, satellites: _Optional[_Iterable[_Union[SatelliteState, _Mapping]]] = ...) -> None: ...

class SatelliteState(_message.Message):
    __slots__ = ("satellite", "state", "outage_until_s", "orbit", "power_margin", "storage_margin", "observations_ahead", "next_observation_s", "next_pass_s")
    SATELLITE_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    OUTAGE_UNTIL_S_FIELD_NUMBER: _ClassVar[int]
    ORBIT_FIELD_NUMBER: _ClassVar[int]
    POWER_MARGIN_FIELD_NUMBER: _ClassVar[int]
    STORAGE_MARGIN_FIELD_NUMBER: _ClassVar[int]
    OBSERVATIONS_AHEAD_FIELD_NUMBER: _ClassVar[int]
    NEXT_OBSERVATION_S_FIELD_NUMBER: _ClassVar[int]
    NEXT_PASS_S_FIELD_NUMBER: _ClassVar[int]
    satellite: str
    state: str
    outage_until_s: int
    orbit: int
    power_margin: float
    storage_margin: float
    observations_ahead: int
    next_observation_s: int
    next_pass_s: int
    def __init__(self, satellite: _Optional[str] = ..., state: _Optional[str] = ..., outage_until_s: _Optional[int] = ..., orbit: _Optional[int] = ..., power_margin: _Optional[float] = ..., storage_margin: _Optional[float] = ..., observations_ahead: _Optional[int] = ..., next_observation_s: _Optional[int] = ..., next_pass_s: _Optional[int] = ...) -> None: ...

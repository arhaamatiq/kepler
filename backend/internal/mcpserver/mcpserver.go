// Package mcpserver exposes Kepler to an operator's agent as Model Context
// Protocol tools.
//
// There are four. Two read: the state of the fleet, and why the plan changed.
// Two ask for a change: a new priority for a task, or an urgent request. The
// asking tools never touch the plan. Each runs the change through the solver
// as a preview and files it as a proposal for a person to confirm.
//
// The listener this is served on is meant to be reachable only through the
// policy gateway in front of it, so a tool call that arrives here has already
// been checked against the agent's policy.
package mcpserver

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"google.golang.org/protobuf/proto"

	solverv1 "github.com/arhaamatiq/kepler/backend/gen/solverv1"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/proposal"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Priorities an agent may ask for. Urgent requests sit far above this range
// and have their own tool, so a priority change can never imitate one.
const (
	MinPriority = 1
	MaxPriority = 10
)

// AgentHeader names the calling agent; it is recorded on every proposal.
const AgentHeader = "X-Kepler-Agent"

// maxChanges bounds how much of a diff is returned to the model. The whole
// diff is always in the proposal a person reviews.
const maxChanges = 20

type Store interface {
	State(ctx context.Context, scenario string) (store.State, error)
	Change(ctx context.Context, scenario string, version int64) (*store.PlanChange, error)
	ChangeTouching(ctx context.Context, scenario, task string) (*store.PlanChange, error)
	EventByID(ctx context.Context, id uuid.UUID) (*store.EventRecord, error)
}

type Solver interface {
	Scenario(ctx context.Context, id string) (*solverv1.Scenario, error)
	FleetState(ctx context.Context, st store.State) (*solverv1.FleetStateReply, error)
}

type Proposer interface {
	Propose(ctx context.Context, scenario, by, reason string, d event.Disruption) (*store.Proposal, error)
}

type Server struct {
	Store     Store
	Solver    Solver
	Proposals Proposer
	Scenarios []string // the first is the default when a call names none

	mu    sync.Mutex
	index map[string]map[string]int32 // scenario -> task id -> index
}

// Handler serves the tools over streamable HTTP. The tools keep no state
// between calls, but sessions are kept: the gateway in front groups an
// agent's calls by session when it weighs one against those before it.
func (s *Server) Handler() http.Handler {
	server := s.MCP()
	return mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{JSONResponse: true, SessionTimeout: 10 * time.Minute})
}

func (s *Server) MCP() *mcp.Server {
	server := mcp.NewServer(&mcp.Implementation{Name: "kepler", Version: "1"}, nil)
	readOnly := &mcp.ToolAnnotations{ReadOnlyHint: true}
	mcp.AddTool(server, &mcp.Tool{
		Name: "get_fleet_state",
		Description: "Readiness of the constellation right now: the plan's version and clock, how many observations " +
			"are scheduled, how many satellites are nominal, derated or in outage, and the details of every " +
			"satellite that is not nominal. Pass `satellite` to also get one satellite's full status.",
		Annotations: readOnly,
	}, s.fleetState)
	mcp.AddTool(server, &mcp.Tool{
		Name: "get_plan_change",
		Description: "Why the plan changed. With no arguments, the most recent change: the event that caused it and " +
			"each observation that was scheduled, moved or dropped, with the reason. Pass `version` for a " +
			"specific plan version, or `task` for the last change that touched that task together with where " +
			"the task stands now.",
		Annotations: readOnly,
	}, s.planChange)
	mcp.AddTool(server, &mcp.Tool{
		Name: "propose_priority_change",
		Description: fmt.Sprintf("Propose a new priority for one task, from %d (lowest) to %d (highest). This does not "+
			"change the plan: it files a proposal with a preview of what the plan would do, and a person "+
			"confirms or rejects it in the console. Call it once per task.", MinPriority, MaxPriority),
	}, s.proposePriority)
	mcp.AddTool(server, &mcp.Tool{
		Name: "propose_urgent_task",
		Description: "Propose that one task be treated as an urgent request, to be observed on the earliest pass " +
			"even if routine observations have to give way. This does not change the plan: it files a " +
			"proposal with a preview, and a person confirms or rejects it in the console.",
	}, s.proposeUrgent)
	return server
}

// ---- reading ---------------------------------------------------------------

type FleetIn struct {
	Scenario  string `json:"scenario,omitempty" jsonschema:"scenario id; omit for the live scenario"`
	Satellite string `json:"satellite,omitempty" jsonschema:"a satellite id whose full status to include"`
}

type SatelliteStatus struct {
	Satellite         string   `json:"satellite"`
	State             string   `json:"state"` // nominal, derated or outage
	OutageUntilS      *int32   `json:"outage_until_s,omitempty"`
	PowerMargin       *float64 `json:"power_margin,omitempty"`
	StorageMargin     *float64 `json:"storage_margin,omitempty"`
	ObservationsAhead int32    `json:"observations_ahead"`
	NextObservationS  *int32   `json:"next_observation_s,omitempty"`
}

type FleetOut struct {
	Scenario    string            `json:"scenario"`
	PlanVersion int64             `json:"plan_version"`
	NowS        int32             `json:"now_s"`
	HorizonS    int32             `json:"horizon_s"`
	Objective   float64           `json:"objective"`
	Scheduled   int               `json:"observations_scheduled"`
	Waiting     int               `json:"tasks_waiting"`
	Satellites  int               `json:"satellites"`
	Nominal     int               `json:"nominal"`
	Derated     int               `json:"derated"`
	Outage      int               `json:"in_outage"`
	NotNominal  []SatelliteStatus `json:"not_nominal"`
	Satellite   *SatelliteStatus  `json:"satellite,omitempty"`
}

func (s *Server) fleetState(ctx context.Context, _ *mcp.CallToolRequest, in FleetIn) (*mcp.CallToolResult, FleetOut, error) {
	id, err := s.scenario(in.Scenario)
	if err != nil {
		return nil, FleetOut{}, err
	}
	st, sc, snap, err := s.load(ctx, id)
	if err != nil {
		return nil, FleetOut{}, err
	}
	fleet, err := s.Solver.FleetState(ctx, st)
	if err != nil {
		return nil, FleetOut{}, err
	}
	out := FleetOut{
		Scenario: id, PlanVersion: st.Version, NowS: st.NowS, HorizonS: sc.HorizonS, Objective: st.Objective,
		Scheduled: len(snap.Tasks), Satellites: len(fleet.Satellites), NotNominal: []SatelliteStatus{},
	}
	known := 0
	for i, task := range sc.Tasks {
		if _, revealed := snap.Arrivals[int32(i)]; revealed || !task.UrgentPool {
			known++
		}
	}
	out.Waiting = known - len(snap.Tasks)
	for _, sat := range fleet.Satellites {
		row := SatelliteStatus{
			Satellite: sat.Satellite, State: sat.State, OutageUntilS: sat.OutageUntilS, PowerMargin: sat.PowerMargin,
			StorageMargin: sat.StorageMargin, ObservationsAhead: sat.ObservationsAhead, NextObservationS: sat.NextObservationS,
		}
		switch sat.State {
		case "outage":
			out.Outage++
		case "derated":
			out.Derated++
		default:
			out.Nominal++
		}
		if sat.State != "nominal" {
			out.NotNominal = append(out.NotNominal, row)
		}
		if in.Satellite != "" && strings.EqualFold(sat.Satellite, in.Satellite) {
			out.Satellite = &row
		}
	}
	if in.Satellite != "" && out.Satellite == nil {
		return nil, FleetOut{}, fmt.Errorf("no satellite %q in scenario %s", in.Satellite, id)
	}
	return nil, out, nil
}

type ChangeIn struct {
	Scenario string `json:"scenario,omitempty" jsonschema:"scenario id; omit for the live scenario"`
	Version  int64  `json:"version,omitempty" jsonschema:"plan version to explain; omit for the most recent"`
	Task     string `json:"task,omitempty" jsonschema:"explain the last change that touched this task id"`
}

type TaskStatus struct {
	Task      string  `json:"task"`
	Priority  float64 `json:"priority"`
	Urgent    bool    `json:"urgent"`
	Scheduled bool    `json:"scheduled"`
	Satellite string  `json:"satellite,omitempty"`
	StartS    *int32  `json:"start_s,omitempty"`
	EndS      *int32  `json:"end_s,omitempty"`
}

type ChangeOut struct {
	Scenario        string          `json:"scenario"`
	Found           bool            `json:"found"`
	Note            string          `json:"note,omitempty"`
	Version         int64           `json:"version,omitempty"`
	Event           string          `json:"event,omitempty"`
	Kind            string          `json:"kind,omitempty"`
	TimeS           int32           `json:"time_s,omitempty"`
	ProposedBy      string          `json:"proposed_by,omitempty"`
	ConfirmedBy     string          `json:"confirmed_by,omitempty"`
	ObjectiveBefore float64         `json:"objective_before,omitempty"`
	ObjectiveAfter  float64         `json:"objective_after,omitempty"`
	ChangesTotal    int             `json:"changes_total"`
	Changes         []solver.Change `json:"changes"`
	Task            *TaskStatus     `json:"task,omitempty"`
}

func (s *Server) planChange(ctx context.Context, _ *mcp.CallToolRequest, in ChangeIn) (*mcp.CallToolResult, ChangeOut, error) {
	id, err := s.scenario(in.Scenario)
	if err != nil {
		return nil, ChangeOut{}, err
	}
	out := ChangeOut{Scenario: id, Changes: []solver.Change{}}
	var change *store.PlanChange
	if in.Task != "" {
		status, err := s.taskStatus(ctx, id, in.Task)
		if err != nil {
			return nil, ChangeOut{}, err
		}
		out.Task = status
		if change, err = s.Store.ChangeTouching(ctx, id, status.Task); err != nil {
			return nil, ChangeOut{}, err
		}
		if change == nil {
			out.Note = "no plan change has touched this task; it stands as the offline plan left it"
			return nil, out, nil
		}
	} else if change, err = s.Store.Change(ctx, id, in.Version); err != nil {
		return nil, ChangeOut{}, err
	} else if change == nil {
		out.Note = "the plan has not changed since the offline plan"
		if in.Version != 0 {
			out.Note = fmt.Sprintf("there is no plan version %d", in.Version)
		}
		return nil, out, nil
	}

	var all []solver.Change
	if err := json.Unmarshal(change.Changes, &all); err != nil {
		return nil, ChangeOut{}, err
	}
	out.Found = true
	out.Version, out.Event, out.Kind, out.TimeS = change.Version, change.Event, change.Kind, change.TimeS
	out.ObjectiveBefore, out.ObjectiveAfter = change.ObjectiveBefore, change.ObjectiveAfter
	out.ChangesTotal = len(all)
	out.Changes = trim(all, in.Task)
	if rec, err := s.Store.EventByID(ctx, change.EventID); err == nil && rec != nil {
		var d event.Disruption
		if json.Unmarshal(rec.Payload, &d) == nil && d.Origin != nil {
			out.ProposedBy, out.ConfirmedBy = d.Origin.ProposedBy, d.Origin.ConfirmedBy
		}
	}
	return nil, out, nil
}

// trim keeps a diff small enough to hand to a model, with the task that was
// asked about first.
func trim(all []solver.Change, task string) []solver.Change {
	out := make([]solver.Change, 0, min(len(all), maxChanges))
	for _, c := range all {
		if task != "" && strings.EqualFold(c.Task, task) {
			out = append(out, c)
		}
	}
	for _, c := range all {
		if len(out) == maxChanges {
			break
		}
		if task == "" || !strings.EqualFold(c.Task, task) {
			out = append(out, c)
		}
	}
	return out
}

// ---- proposing -------------------------------------------------------------

type PriorityIn struct {
	Scenario string  `json:"scenario,omitempty" jsonschema:"scenario id; omit for the live scenario"`
	Task     string  `json:"task" jsonschema:"task id, for example M0412"`
	Priority float64 `json:"priority" jsonschema:"new priority, from 1 (lowest) to 10 (highest)"`
	Reason   string  `json:"reason,omitempty" jsonschema:"why the operator wants this, in a sentence"`
}

type UrgentIn struct {
	Scenario string `json:"scenario,omitempty" jsonschema:"scenario id; omit for the live scenario"`
	Task     string `json:"task" jsonschema:"task id, for example M0412"`
	Reason   string `json:"reason,omitempty" jsonschema:"why the operator wants this, in a sentence"`
}

type ProposalOut struct {
	ProposalID      string          `json:"proposal_id"`
	Status          string          `json:"status"`
	Next            string          `json:"next"`
	Summary         string          `json:"summary"`
	PlanVersion     int64           `json:"plan_version"`
	ObjectiveBefore float64         `json:"objective_before"`
	ObjectiveAfter  float64         `json:"objective_after"`
	ChangesTotal    int             `json:"changes_total"`
	Changes         []solver.Change `json:"changes"`
}

func (s *Server) proposePriority(ctx context.Context, req *mcp.CallToolRequest, in PriorityIn) (*mcp.CallToolResult, ProposalOut, error) {
	if in.Priority < MinPriority || in.Priority > MaxPriority {
		return nil, ProposalOut{}, fmt.Errorf("priority must be between %d and %d; %g is outside what an agent may propose",
			MinPriority, MaxPriority, in.Priority)
	}
	return s.propose(ctx, req, in.Scenario, in.Task, in.Reason, func(task string) event.Disruption {
		return event.Disruption{Type: event.Priority, Task: task, Priority: in.Priority}
	})
}

func (s *Server) proposeUrgent(ctx context.Context, req *mcp.CallToolRequest, in UrgentIn) (*mcp.CallToolResult, ProposalOut, error) {
	return s.propose(ctx, req, in.Scenario, in.Task, in.Reason, func(task string) event.Disruption {
		return event.Disruption{Type: event.Urgent, Tasks: []string{task}}
	})
}

func (s *Server) propose(ctx context.Context, req *mcp.CallToolRequest, scenario, task, reason string,
	build func(task string) event.Disruption) (*mcp.CallToolResult, ProposalOut, error) {
	id, err := s.scenario(scenario)
	if err != nil {
		return nil, ProposalOut{}, err
	}
	name, _, err := s.task(ctx, id, task)
	if err != nil {
		return nil, ProposalOut{}, err
	}
	p, err := s.Proposals.Propose(ctx, id, agent(req), reason, build(name))
	var invalid *proposal.ErrInvalid
	if errors.As(err, &invalid) {
		return nil, ProposalOut{}, fmt.Errorf("not possible for the current plan: %s", invalid.Reason)
	}
	if err != nil {
		return nil, ProposalOut{}, err
	}
	var all []solver.Change
	if err := json.Unmarshal(p.Changes, &all); err != nil {
		return nil, ProposalOut{}, err
	}
	return nil, ProposalOut{
		ProposalID: p.ID.String(), Status: p.Status,
		Next:    "Nothing has changed yet. A person must confirm this proposal in the console before it takes effect.",
		Summary: p.Summary, PlanVersion: p.BaseVersion, ObjectiveBefore: p.ObjectiveBefore, ObjectiveAfter: p.ObjectiveAfter,
		ChangesTotal: len(all), Changes: trim(all, name),
	}, nil
}

func agent(req *mcp.CallToolRequest) string {
	if req != nil && req.Extra != nil {
		if name := req.Extra.Header.Get(AgentHeader); name != "" {
			return name
		}
	}
	return "agent"
}

// ---- shared ----------------------------------------------------------------

func (s *Server) scenario(id string) (string, error) {
	if id == "" && len(s.Scenarios) > 0 {
		return s.Scenarios[0], nil
	}
	for _, known := range s.Scenarios {
		if known == id {
			return id, nil
		}
	}
	return "", fmt.Errorf("unknown scenario %q; the live scenario is %s", id, strings.Join(s.Scenarios, ", "))
}

func (s *Server) load(ctx context.Context, id string) (store.State, *solverv1.Scenario, *solverv1.Snapshot, error) {
	st, err := s.Store.State(ctx, id)
	if err != nil {
		return st, nil, nil, err
	}
	sc, err := s.Solver.Scenario(ctx, id)
	if err != nil {
		return st, nil, nil, err
	}
	snap := &solverv1.Snapshot{}
	return st, sc, snap, proto.Unmarshal(st.Snapshot, snap)
}

// task resolves a task id as the model wrote it to the scenario's own
// spelling and index.
func (s *Server) task(ctx context.Context, scenario, task string) (string, int32, error) {
	sc, err := s.Solver.Scenario(ctx, scenario)
	if err != nil {
		return "", 0, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.index == nil {
		s.index = map[string]map[string]int32{}
	}
	if s.index[scenario] == nil {
		ids := make(map[string]int32, len(sc.Tasks))
		for i, t := range sc.Tasks {
			ids[strings.ToUpper(t.Id)] = int32(i)
		}
		s.index[scenario] = ids
	}
	i, ok := s.index[scenario][strings.ToUpper(strings.TrimSpace(task))]
	if !ok {
		return "", 0, fmt.Errorf("no task %q in scenario %s", task, scenario)
	}
	return sc.Tasks[i].Id, i, nil
}

func (s *Server) taskStatus(ctx context.Context, scenario, task string) (*TaskStatus, error) {
	name, index, err := s.task(ctx, scenario, task)
	if err != nil {
		return nil, err
	}
	_, sc, snap, err := s.load(ctx, scenario)
	if err != nil {
		return nil, err
	}
	_, revealed := snap.Arrivals[index]
	out := &TaskStatus{Task: name, Priority: sc.Tasks[index].Priority, Urgent: revealed}
	if p, ok := snap.Priorities[index]; ok {
		out.Priority = p
	}
	for i, t := range snap.Tasks {
		if t == index {
			out.Scheduled = true
			out.Satellite = sc.Satellites[snap.Satellites[i]].Id
			out.StartS, out.EndS = &snap.Starts[i], &snap.Ends[i]
		}
	}
	return out, nil
}

package mcpserver

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"google.golang.org/protobuf/proto"

	solverv1 "github.com/arhaamatiq/kepler/backend/gen/solverv1"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/proposal"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// A two-satellite world: M001 scheduled on Sa01, M002 waiting, M003 an urgent
// task nobody has asked for yet. Sa02 is in outage.
type world struct {
	proposed []event.Disruption
	refuse   string
}

func (w *world) State(context.Context, string) (store.State, error) {
	snap, _ := proto.Marshal(&solverv1.Snapshot{
		Scenario: "demo", Version: 7, NowS: 600,
		Tasks: []int32{0}, Windows: []int32{0}, Starts: []int32{900}, Satellites: []int32{0}, Ends: []int32{930},
		Priorities: map[int32]float64{0: 8},
	})
	return store.State{Scenario: "demo", Version: 7, NowS: 600, Objective: 8, Snapshot: snap}, nil
}

var lastChange = store.PlanChange{
	Scenario: "demo", Version: 7, EventID: uuid.MustParse("7b0c1f0e-58a5-4b0a-9a57-0d9b1f3d2c11"),
	Event: "outage of Sa02 until t=1200 s", Kind: event.Outage, TimeS: 600, ObjectiveBefore: 5, ObjectiveAfter: 8,
	Changes: json.RawMessage(`[
		{"task":"M009","kind":"dropped","before":{"satellite":"Sa02","start_s":700,"end_s":730},"after":null,"reason":"slot lost to outage of Sa02"},
		{"task":"M001","kind":"moved","before":{"satellite":"Sa02","start_s":650,"end_s":680},"after":{"satellite":"Sa01","start_s":900,"end_s":930},"reason":"slot lost to outage of Sa02; re-planned"}]`),
}

func (w *world) Change(_ context.Context, _ string, version int64) (*store.PlanChange, error) {
	if version != 0 && version != 7 {
		return nil, nil
	}
	return &lastChange, nil
}

func (w *world) ChangeTouching(_ context.Context, _, task string) (*store.PlanChange, error) {
	if task == "M001" {
		return &lastChange, nil
	}
	return nil, nil
}

func (w *world) EventByID(context.Context, uuid.UUID) (*store.EventRecord, error) {
	return &store.EventRecord{Payload: json.RawMessage(`{"type":"outage","time_s":600}`)}, nil
}

func (w *world) Scenario(context.Context, string) (*solverv1.Scenario, error) {
	return &solverv1.Scenario{
		Id: "demo", HorizonS: 43200,
		Satellites: []*solverv1.Satellite{{Id: "Sa01"}, {Id: "Sa02"}},
		Tasks: []*solverv1.Task{
			{Id: "M001", Priority: 4}, {Id: "M002", Priority: 2}, {Id: "M003", Priority: 100, UrgentPool: true},
		},
	}, nil
}

func (w *world) FleetState(context.Context, store.State) (*solverv1.FleetStateReply, error) {
	until := int32(1200)
	return &solverv1.FleetStateReply{Satellites: []*solverv1.SatelliteState{
		{Satellite: "Sa01", State: "nominal", ObservationsAhead: 1},
		{Satellite: "Sa02", State: "outage", OutageUntilS: &until},
	}}, nil
}

func (w *world) Propose(_ context.Context, scenario, by, reason string, d event.Disruption) (*store.Proposal, error) {
	if w.refuse != "" {
		return nil, &proposal.ErrInvalid{Reason: w.refuse}
	}
	w.proposed = append(w.proposed, d)
	return &store.Proposal{
		ID: uuid.New(), Scenario: scenario, ProposedBy: by, Reason: reason, Status: store.ProposalPending,
		BaseVersion: 7, Summary: "priority of M002 set to 9", ObjectiveBefore: 8, ObjectiveAfter: 17,
		Changes: json.RawMessage(`[{"task":"M002","kind":"scheduled","before":null,"after":{"satellite":"Sa01","start_s":1000,"end_s":1030},"reason":"scheduled at its new priority of 9"}]`),
	}, nil
}

func connect(t *testing.T, w *world) *mcp.ClientSession {
	t.Helper()
	srv := &Server{Store: w, Solver: w, Proposals: w, Scenarios: []string{"demo"}}
	serverSide, clientSide := mcp.NewInMemoryTransports()
	ctx := context.Background()
	if _, err := srv.MCP().Connect(ctx, serverSide, nil); err != nil {
		t.Fatal(err)
	}
	session, err := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "1"}, nil).Connect(ctx, clientSide, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { session.Close() })
	return session
}

// call returns the tool's structured output, or its error text.
func call(t *testing.T, session *mcp.ClientSession, tool string, args map[string]any) (map[string]any, string) {
	t.Helper()
	res, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: args})
	if err != nil {
		t.Fatalf("%s: %v", tool, err)
	}
	text := res.Content[0].(*mcp.TextContent).Text
	if res.IsError {
		return nil, text
	}
	var out map[string]any
	if err := json.Unmarshal([]byte(text), &out); err != nil {
		t.Fatalf("%s returned %q: %v", tool, text, err)
	}
	return out, ""
}

func TestToolsAreTheFourAnAgentMayUse(t *testing.T) {
	tools, err := connect(t, &world{}).ListTools(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, tool := range tools.Tools {
		names = append(names, tool.Name)
		if readOnly := strings.HasPrefix(tool.Name, "get_"); tool.Annotations != nil && tool.Annotations.ReadOnlyHint != readOnly {
			t.Errorf("%s: read-only hint is %v", tool.Name, tool.Annotations.ReadOnlyHint)
		}
	}
	if got := strings.Join(names, " "); got != "get_fleet_state get_plan_change propose_priority_change propose_urgent_task" {
		t.Fatalf("tools: %s", got)
	}
}

func TestFleetStateCountsAndNamesWhatNeedsAttention(t *testing.T) {
	out, _ := call(t, connect(t, &world{}), "get_fleet_state", map[string]any{"satellite": "sa01"})
	if out["nominal"] != 1.0 || out["in_outage"] != 1.0 || out["observations_scheduled"] != 1.0 {
		t.Fatalf("counts: %v", out)
	}
	if out["tasks_waiting"] != 1.0 { // M002; the unrevealed urgent task does not count
		t.Fatalf("waiting: %v", out["tasks_waiting"])
	}
	down := out["not_nominal"].([]any)
	if len(down) != 1 || down[0].(map[string]any)["satellite"] != "Sa02" {
		t.Fatalf("not nominal: %v", down)
	}
	if out["satellite"].(map[string]any)["satellite"] != "Sa01" {
		t.Fatalf("asked-for satellite: %v", out["satellite"])
	}
}

func TestPlanChangeForATaskLeadsWithThatTask(t *testing.T) {
	session := connect(t, &world{})
	out, _ := call(t, session, "get_plan_change", map[string]any{"task": "m001"})
	changes := out["changes"].([]any)
	if out["version"] != 7.0 || changes[0].(map[string]any)["task"] != "M001" || out["changes_total"] != 2.0 {
		t.Fatalf("change: %v", out)
	}
	status := out["task"].(map[string]any)
	if status["scheduled"] != true || status["satellite"] != "Sa01" || status["priority"] != 8.0 {
		t.Fatalf("status: %v", status) // priority is the override, not the scenario's 4
	}

	out, _ = call(t, session, "get_plan_change", map[string]any{"task": "M002"})
	if out["found"] != false || out["task"].(map[string]any)["scheduled"] != false {
		t.Fatalf("untouched task: %v", out)
	}
	if _, msg := call(t, session, "get_plan_change", map[string]any{"task": "M999"}); !strings.Contains(msg, "no task") {
		t.Fatalf("unknown task: %q", msg)
	}
}

func TestProposalsAreFiledNotApplied(t *testing.T) {
	w := &world{}
	session := connect(t, w)
	out, _ := call(t, session, "propose_priority_change", map[string]any{"task": "m002", "priority": 9, "reason": "flood survey"})
	if out["status"] != "pending" || !strings.Contains(out["next"].(string), "person must confirm") {
		t.Fatalf("proposal: %v", out)
	}
	if len(w.proposed) != 1 || w.proposed[0].Type != event.Priority || w.proposed[0].Task != "M002" || w.proposed[0].Priority != 9 {
		t.Fatalf("proposed: %+v", w.proposed)
	}

	call(t, session, "propose_urgent_task", map[string]any{"task": "M003"})
	if len(w.proposed) != 2 || w.proposed[1].Type != event.Urgent || w.proposed[1].Tasks[0] != "M003" {
		t.Fatalf("proposed: %+v", w.proposed)
	}
}

func TestOutOfRangePrioritiesNeverReachTheProposer(t *testing.T) {
	w := &world{}
	session := connect(t, w)
	for _, priority := range []float64{0, 0.5, 10.5, 100, -3} {
		_, msg := call(t, session, "propose_priority_change", map[string]any{"task": "M002", "priority": priority})
		if !strings.Contains(msg, "between 1 and 10") {
			t.Errorf("priority %g: %q", priority, msg)
		}
	}
	if len(w.proposed) != 0 {
		t.Fatalf("proposed: %+v", w.proposed)
	}
}

func TestTheSolversRefusalIsPassedBackToTheAgent(t *testing.T) {
	w := &world{refuse: "not unrevealed urgent tasks: M001"}
	_, msg := call(t, connect(t, w), "propose_urgent_task", map[string]any{"task": "M001"})
	if !strings.Contains(msg, "not possible for the current plan") || !strings.Contains(msg, "M001") {
		t.Fatalf("refusal: %q", msg)
	}
}

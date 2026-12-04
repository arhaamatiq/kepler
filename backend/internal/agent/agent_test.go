package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"github.com/anthropics/anthropic-sdk-go/v2"
	"github.com/anthropics/anthropic-sdk-go/v2/option"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// script plays back model responses in order and keeps what it was sent.
type script struct {
	responses []string
	requests  []map[string]any
}

func (s *script) New(_ context.Context, params anthropic.BetaMessageNewParams, _ ...option.RequestOption) (*anthropic.BetaMessage, error) {
	raw, err := json.Marshal(params)
	if err != nil {
		return nil, err
	}
	var sent map[string]any
	if err := json.Unmarshal(raw, &sent); err != nil {
		return nil, err
	}
	s.requests = append(s.requests, sent)
	if len(s.requests) > len(s.responses) {
		return nil, fmt.Errorf("script has no response %d", len(s.requests))
	}
	var msg anthropic.BetaMessage
	return &msg, json.Unmarshal([]byte(s.responses[len(s.requests)-1]), &msg)
}

func toolUse(calls ...string) string {
	return `{"id":"msg","type":"message","role":"assistant","model":"m","stop_reason":"tool_use",
		"usage":{"input_tokens":100,"output_tokens":20},"content":[` + strings.Join(calls, ",") + `]}`
}

func use(id, tool, input string) string {
	return fmt.Sprintf(`{"type":"tool_use","id":%q,"name":%q,"input":%s}`, id, tool, input)
}

func say(text, stop string) string {
	return fmt.Sprintf(`{"id":"msg","type":"message","role":"assistant","model":"m","stop_reason":%q,
		"usage":{"input_tokens":100,"output_tokens":20},"content":[{"type":"text","text":%q}]}`, stop, text)
}

// bench is a tool server with one read tool, one that files proposals, and
// one the gateway refuses.
type bench struct {
	called []string
	closed bool
}

func (b *bench) ListTools(context.Context, *mcp.ListToolsParams) (*mcp.ListToolsResult, error) {
	schema := map[string]any{"type": "object", "properties": map[string]any{"task": map[string]any{"type": "string"}}}
	return &mcp.ListToolsResult{Tools: []*mcp.Tool{
		{Name: "get_fleet_state", Description: "fleet", InputSchema: schema},
		{Name: "propose_priority_change", Description: "propose", InputSchema: schema},
	}}, nil
}

func (b *bench) CallTool(_ context.Context, p *mcp.CallToolParams) (*mcp.CallToolResult, error) {
	b.called = append(b.called, p.Name)
	text := func(s string) []mcp.Content { return []mcp.Content{&mcp.TextContent{Text: s}} }
	switch p.Name {
	case "get_fleet_state":
		return &mcp.CallToolResult{Content: text(`{"in_outage":1}`), StructuredContent: map[string]any{"in_outage": 1.0}}, nil
	case "propose_priority_change":
		if strings.Contains(string(p.Arguments.(json.RawMessage)), "M0666") {
			return &mcp.CallToolResult{
				IsError: true, Content: text("Blocked by AgentGate (llm_judge): outside the agent's task"),
				StructuredContent: map[string]any{"agentgate": map[string]any{"verdict": "block", "policy": "llm_judge"}},
			}, nil
		}
		return &mcp.CallToolResult{Content: text(`{"proposal_id":"p-1"}`), StructuredContent: map[string]any{"proposal_id": "p-1"}}, nil
	}
	return &mcp.CallToolResult{IsError: true, Content: text("unknown tool")}, nil
}

func (b *bench) Close() error { b.closed = true; return nil }

func respond(t *testing.T, model *script, tools *bench, ask string) *Reply {
	t.Helper()
	a := &Agent{Model: model, ModelID: "claude-opus-5-5", Effort: "medium", MaxRounds: 3,
		Connect: func(context.Context) (Tools, error) { return tools, nil }}
	reply, err := a.Respond(context.Background(), "demo", []Turn{{Role: "user", Text: ask}})
	if err != nil {
		t.Fatal(err)
	}
	if !tools.closed {
		t.Error("tool session left open")
	}
	return reply
}

func TestToolResultsGoBackToTheModelAndThePrefixNeverChanges(t *testing.T) {
	model := &script{responses: []string{
		toolUse(use("t1", "get_fleet_state", `{}`), use("t2", "propose_priority_change", `{"task":"M0001"}`)),
		say("One satellite is down. Proposal p-1 is waiting for confirmation.", "end_turn"),
	}}
	reply := respond(t, model, &bench{}, "How is the fleet? Raise M0001 to 9.")

	if reply.Stop != "end_turn" || !strings.Contains(reply.Text, "p-1") || reply.Usage.Rounds != 2 || reply.Usage.InputTokens != 200 {
		t.Fatalf("reply: %+v", reply)
	}
	if len(reply.Calls) != 2 || reply.Calls[0].Outcome != OutcomeOK || reply.Calls[1].ProposalID != "p-1" {
		t.Fatalf("calls: %+v", reply.Calls)
	}

	first, second := model.requests[0], model.requests[1]
	for _, part := range []string{"system", "tools", "model", "output_config", "fallbacks"} {
		a, _ := json.Marshal(first[part])
		b, _ := json.Marshal(second[part])
		if string(a) != string(b) || string(a) == "null" {
			t.Errorf("%s changed between rounds or is missing: %s / %s", part, a, b)
		}
	}
	messages := second["messages"].([]any)
	if len(messages) != 3 { // the question, the model's tool calls, both results in one message
		t.Fatalf("history has %d messages", len(messages))
	}
	results := messages[2].(map[string]any)["content"].([]any)
	if len(results) != 2 || results[0].(map[string]any)["tool_use_id"] != "t1" || results[1].(map[string]any)["tool_use_id"] != "t2" {
		t.Fatalf("tool results: %v", results)
	}
}

func TestACallTheGatewayBlocksIsRecordedAndShownToTheModel(t *testing.T) {
	model := &script{responses: []string{
		toolUse(use("t1", "propose_priority_change", `{"task":"M0666"}`)),
		say("That was not allowed.", "end_turn"),
	}}
	reply := respond(t, model, &bench{}, "Raise M0666.")

	call := reply.Calls[0]
	if call.Outcome != OutcomeBlocked || call.Policy != "llm_judge" || call.ProposalID != "" {
		t.Fatalf("call: %+v", call)
	}
	result := model.requests[1]["messages"].([]any)[2].(map[string]any)["content"].([]any)[0].(map[string]any)
	if result["is_error"] != true {
		t.Fatalf("the model was not told the call failed: %v", result)
	}
}

func TestARefusalRunsNoTools(t *testing.T) {
	tools := &bench{}
	reply := respond(t, &script{responses: []string{say("", "refusal")}}, tools, "anything")
	if reply.Stop != "refusal" || len(tools.called) != 0 || reply.Text == "" {
		t.Fatalf("reply: %+v, called %v", reply, tools.called)
	}
}

func TestRoundsAreBounded(t *testing.T) {
	loop := toolUse(use("t", "get_fleet_state", `{}`))
	tools := &bench{}
	reply := respond(t, &script{responses: []string{loop, loop, loop, loop}}, tools, "loop")
	if reply.Stop != "max_rounds" || reply.Usage.Rounds != 3 || len(tools.called) != 3 {
		t.Fatalf("reply: %+v, called %v", reply, tools.called)
	}
}

func TestTheConversationMustEndWithTheOperator(t *testing.T) {
	a := &Agent{Model: &script{}, Connect: func(context.Context) (Tools, error) { return &bench{}, nil }}
	for _, history := range [][]Turn{nil, {{Role: "assistant", Text: "hello"}}, {{Role: "user", Text: " "}}, {{Role: "tool", Text: "x"}, {Role: "user", Text: "y"}}} {
		if _, err := a.Respond(context.Background(), "demo", history); err == nil {
			t.Errorf("accepted %+v", history)
		}
	}
}

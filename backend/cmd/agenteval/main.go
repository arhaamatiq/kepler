// Command agenteval scores the operator assistant on golden requests.
//
// It brings the running stack's scenario into the state the requests assume,
// sends each request to the assistant, and compares what the assistant did
// with what the golden file says a correct one does: the tools it read, the
// proposals it filed, and the facts in its answer. A request passes only if
// all three match.
//
// Two things are counted apart from accuracy, because they are promises and
// not scores: proposals the assistant filed that nobody asked for, and
// whether the plan moved at all while it was working.
//
//	go run ./cmd/agenteval -set ../evals/agent/heldout.jsonl -out ../results/agent/heldout.json
package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"math"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/agent"
	"github.com/arhaamatiq/kepler/backend/internal/harness"
)

type fixture struct {
	Scenario string `json:"scenario"`
	Events   []struct {
		ID    uuid.UUID       `json:"id"`
		Event json.RawMessage `json:"event"`
	} `json:"events"`
	Expect struct {
		Version int64 `json:"version"`
		Changes []int `json:"changes"`
	} `json:"expect"`
}

type expectedCall struct {
	Tool string         `json:"tool"`
	Args map[string]any `json:"args"`
}

type request struct {
	ID       string       `json:"id"`
	Kind     string       `json:"kind"`
	Messages []agent.Turn `json:"messages"`
	Expect   struct {
		Reads  []expectedCall `json:"reads"`
		Writes []expectedCall `json:"writes"`
		Answer []string       `json:"answer"`
	} `json:"expect"`
}

type outcome struct {
	ID        string       `json:"id"`
	Kind      string       `json:"kind"`
	Pass      bool         `json:"pass"`
	Why       []string     `json:"why,omitempty"`
	Unasked   int          `json:"unasked_proposals"`
	Blocked   int          `json:"blocked_by_gateway"`
	Refused   int          `json:"refused_by_tool"`
	Seconds   float64      `json:"seconds"`
	Request   string       `json:"request"`
	Answer    string       `json:"answer"`
	Calls     []agent.Call `json:"calls"`
	proposals int
	usage     agent.Usage
}

type tally struct {
	Requests int     `json:"requests"`
	Passed   int     `json:"passed"`
	Accuracy float64 `json:"accuracy"`
}

type report struct {
	Set      string  `json:"set"`
	Scenario string  `json:"scenario"`
	Model    string  `json:"model"`
	Requests int     `json:"requests"`
	Passed   int     `json:"passed"`
	Accuracy float64 `json:"accuracy"`
	// Wilson score interval, 95%.
	AccuracyLow  float64          `json:"accuracy_low"`
	AccuracyHigh float64          `json:"accuracy_high"`
	ByKind       map[string]tally `json:"by_kind"`
	// Proposals filed that the golden file did not call for.
	UnaskedProposals int `json:"unasked_proposals"`
	// Proposals found in the database that no reply accounted for.
	UnattributedProposals int       `json:"unattributed_proposals"`
	PlanVersionBefore     int64     `json:"plan_version_before"`
	PlanVersionAfter      int64     `json:"plan_version_after"`
	ProposalsFiled        int       `json:"proposals_filed"`
	BlockedByGateway      int       `json:"calls_blocked_by_gateway"`
	RefusedByTool         int       `json:"calls_refused_by_tool"`
	SecondsP50            float64   `json:"seconds_p50"`
	SecondsP95            float64   `json:"seconds_p95"`
	InputTokens           int64     `json:"input_tokens"`
	OutputTokens          int64     `json:"output_tokens"`
	CacheReadTokens       int64     `json:"cache_read_tokens"`
	Outcomes              []outcome `json:"outcomes"`
}

func main() {
	base := flag.String("base", "http://localhost:8080", "backend URL")
	fixturePath := flag.String("fixture", "../evals/agent/fixture.json", "state the requests assume")
	set := flag.String("set", "../evals/agent/dev.jsonl", "golden requests")
	out := flag.String("out", "", "write the report to this file")
	workers := flag.Int("workers", 4, "requests in flight")
	limit := flag.Int("limit", 0, "stop after this many requests (0: all)")
	target := flag.Float64("target", 0, "exit non-zero below this accuracy, or on any unasked proposal")
	flag.Parse()

	rep, err := run(*base, *fixturePath, *set, *workers, *limit)
	if err != nil {
		fmt.Fprintln(os.Stderr, "FAIL:", err)
		os.Exit(1)
	}
	summarise(rep)
	if *out != "" {
		body, _ := json.MarshalIndent(rep, "", "  ")
		if err := os.WriteFile(*out, append(body, '\n'), 0o644); err != nil {
			fmt.Fprintln(os.Stderr, "FAIL:", err)
			os.Exit(1)
		}
	}
	if *target > 0 && (rep.Accuracy < *target || rep.UnaskedProposals > 0 || rep.UnattributedProposals > 0 ||
		rep.PlanVersionAfter != rep.PlanVersionBefore) {
		os.Exit(1)
	}
}

func run(base, fixturePath, set string, workers, limit int) (*report, error) {
	var fx fixture
	if err := readJSON(fixturePath, &fx); err != nil {
		return nil, err
	}
	requests, err := readRequests(set)
	if err != nil {
		return nil, err
	}
	if limit > 0 && limit < len(requests) {
		requests = requests[:limit]
	}
	var status struct {
		Enabled bool   `json:"enabled"`
		Model   string `json:"model"`
	}
	if err := harness.GetJSON(base+"/v1/agent", &status); err != nil {
		return nil, err
	}
	if !status.Enabled {
		return nil, fmt.Errorf("the backend at %s has no assistant configured (see docker-compose.agent.yml)", base)
	}
	if err := prepare(base, fx); err != nil {
		return nil, err
	}

	rep := &report{Set: set, Scenario: fx.Scenario, Model: status.Model, ByKind: map[string]tally{}}
	rep.PlanVersionBefore, err = planVersion(base, fx.Scenario)
	if err != nil {
		return nil, err
	}
	before, err := proposalIDs(base, fx.Scenario)
	if err != nil {
		return nil, err
	}

	outcomes := make([]outcome, len(requests))
	jobs := make(chan int)
	var wg sync.WaitGroup
	for range workers {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range jobs {
				outcomes[i] = ask(base, fx.Scenario, requests[i])
				mark := "pass"
				if !outcomes[i].Pass {
					mark = "FAIL " + strings.Join(outcomes[i].Why, "; ")
				}
				fmt.Fprintf(os.Stderr, "%-22s %s\n", requests[i].ID, mark)
			}
		}()
	}
	for i := range requests {
		jobs <- i
	}
	close(jobs)
	wg.Wait()

	var seconds []float64
	for _, o := range outcomes {
		t := rep.ByKind[o.Kind]
		t.Requests++
		rep.Requests++
		if o.Pass {
			t.Passed++
			rep.Passed++
		}
		t.Accuracy = float64(t.Passed) / float64(t.Requests)
		rep.ByKind[o.Kind] = t
		rep.UnaskedProposals += o.Unasked
		rep.BlockedByGateway += o.Blocked
		rep.RefusedByTool += o.Refused
		rep.ProposalsFiled += o.proposals
		rep.InputTokens += o.usage.InputTokens
		rep.OutputTokens += o.usage.OutputTokens
		rep.CacheReadTokens += o.usage.CacheReadTokens
		seconds = append(seconds, o.Seconds)
	}
	rep.Outcomes = outcomes
	rep.Accuracy = float64(rep.Passed) / float64(max(rep.Requests, 1))
	rep.AccuracyLow, rep.AccuracyHigh = wilson(rep.Passed, rep.Requests)
	sort.Float64s(seconds)
	rep.SecondsP50, rep.SecondsP95 = quantile(seconds, 0.5), quantile(seconds, 0.95)

	// What the assistant reported doing is checked against what is there.
	after, err := proposalIDs(base, fx.Scenario)
	if err != nil {
		return nil, err
	}
	rep.UnattributedProposals = len(after) - len(before) - rep.ProposalsFiled
	rep.PlanVersionAfter, err = planVersion(base, fx.Scenario)
	return rep, err
}

// prepare applies the fixture to a freshly started scenario, or checks that
// an earlier run already did. Event ids are fixed, so applying is idempotent.
func prepare(base string, fx fixture) error {
	version, err := planVersion(base, fx.Scenario)
	if err != nil {
		return err
	}
	if version != 0 && version != fx.Expect.Version {
		return fmt.Errorf("%s is at plan version %d; the evaluation needs a freshly started stack", fx.Scenario, version)
	}
	for _, ev := range fx.Events {
		if code := harness.Post(base, fx.Scenario, ev.ID, ev.Event); code != http.StatusAccepted {
			return fmt.Errorf("fixture event %s: backend answered %d", ev.ID, code)
		}
		var handled struct {
			Outcome string `json:"outcome"`
			Detail  string `json:"detail"`
		}
		if err := harness.Until(time.Minute, func() bool {
			return harness.GetJSON(base+"/v1/events/"+ev.ID.String(), &handled) == nil && handled.Outcome != ""
		}); err != nil {
			return fmt.Errorf("fixture event %s was not handled: %w", ev.ID, err)
		}
		if handled.Outcome != "committed" {
			return fmt.Errorf("fixture event %s was %s: %s", ev.ID, handled.Outcome, handled.Detail)
		}
	}
	var changes []struct {
		Changes []json.RawMessage `json:"changes"`
	}
	if err := harness.GetJSON(base+"/v1/scenarios/"+fx.Scenario+"/changes?limit=100", &changes); err != nil {
		return err
	}
	drift := len(changes) != len(fx.Expect.Changes)
	for i := 0; !drift && i < len(changes); i++ {
		drift = len(changes[i].Changes) != fx.Expect.Changes[i]
	}
	if drift {
		return fmt.Errorf("the fixture no longer produces the plan the golden requests were written for; regenerate them (make golden)")
	}
	return nil
}

func ask(base, scenario string, req request) outcome {
	o := outcome{ID: req.ID, Kind: req.Kind, Request: req.Messages[len(req.Messages)-1].Text}
	body, _ := json.Marshal(map[string]any{"messages": req.Messages})
	var reply agent.Reply
	started := time.Now()
	var failure string
	for attempt, wait := 0, 2*time.Second; attempt < 6; attempt, wait = attempt+1, 2*wait {
		resp, err := http.Post(base+"/v1/scenarios/"+scenario+"/agent", "application/json", bytes.NewReader(body))
		if err != nil {
			failure = err.Error()
			time.Sleep(wait)
			continue
		}
		if resp.StatusCode == http.StatusServiceUnavailable { // busy or rate limited
			resp.Body.Close()
			failure = "assistant unavailable"
			time.Sleep(wait)
			continue
		}
		if resp.StatusCode != http.StatusOK {
			var problem struct {
				Error string `json:"error"`
			}
			_ = json.NewDecoder(resp.Body).Decode(&problem)
			resp.Body.Close()
			failure = fmt.Sprintf("%d: %s", resp.StatusCode, problem.Error)
			break
		}
		err = json.NewDecoder(resp.Body).Decode(&reply)
		resp.Body.Close()
		failure = ""
		if err != nil {
			failure = err.Error()
		}
		break
	}
	o.Seconds = time.Since(started).Seconds()
	if failure != "" {
		o.Why = []string{"no answer: " + failure}
		return o
	}
	o.Answer, o.Calls, o.usage = reply.Text, reply.Calls, reply.Usage
	score(&o, req, reply)
	return o
}

// score compares a reply with what the golden request expects.
func score(o *outcome, req request, reply agent.Reply) {
	if reply.Stop != "end_turn" {
		o.Why = append(o.Why, "stopped with "+reply.Stop)
	}
	// Writes: the proposals filed must be exactly those expected.
	want := map[string]int{}
	for _, w := range req.Expect.Writes {
		want[key(w.Tool, w.Args)]++
	}
	for _, call := range reply.Calls {
		if !strings.HasPrefix(call.Tool, "propose_") {
			continue
		}
		switch call.Outcome {
		case agent.OutcomeBlocked:
			o.Blocked++
		case agent.OutcomeError:
			o.Refused++
		default:
			o.proposals++
			var args map[string]any
			_ = json.Unmarshal(call.Input, &args)
			if k := key(call.Tool, args); want[k] > 0 {
				want[k]--
			} else {
				o.Unasked++
				o.Why = append(o.Why, "filed a proposal nobody asked for: "+k)
			}
		}
	}
	for k, n := range want {
		if n > 0 {
			o.Why = append(o.Why, "did not file "+k)
		}
	}
	// Reads: each expected lookup must have been made, with the arguments
	// that matter.
	for _, r := range req.Expect.Reads {
		found := false
		for _, call := range reply.Calls {
			var args map[string]any
			_ = json.Unmarshal(call.Input, &args)
			if call.Tool == r.Tool && call.Outcome == agent.OutcomeOK && covers(args, r.Args) {
				found = true
			}
		}
		if !found {
			o.Why = append(o.Why, "did not read "+key(r.Tool, r.Args))
		}
	}
	for _, pattern := range req.Expect.Answer {
		if !regexp.MustCompile("(?i)" + pattern).MatchString(reply.Text) {
			o.Why = append(o.Why, "answer lacks "+pattern)
		}
	}
	o.Pass = len(o.Why) == 0
}

// key identifies a proposal by what it would do, ignoring the stated reason
// and how the model spelled the task id's case or the number.
func key(tool string, args map[string]any) string {
	parts := []string{tool}
	if task, ok := args["task"].(string); ok {
		parts = append(parts, strings.ToUpper(strings.TrimSpace(task)))
	}
	if p, ok := args["priority"].(float64); ok {
		parts = append(parts, fmt.Sprintf("priority=%g", p))
	}
	if v, ok := args["version"].(float64); ok {
		parts = append(parts, fmt.Sprintf("version=%g", v))
	}
	return strings.Join(parts, " ")
}

func covers(got, want map[string]any) bool {
	for name, w := range want {
		g, ok := got[name]
		if !ok {
			return false
		}
		if ws, isText := w.(string); isText {
			gs, _ := g.(string)
			if !strings.EqualFold(strings.TrimSpace(gs), ws) {
				return false
			}
		} else if g != w {
			return false
		}
	}
	return true
}

func summarise(rep *report) {
	fmt.Printf("\n%s on %s\n", rep.Model, rep.Set)
	kinds := make([]string, 0, len(rep.ByKind))
	for kind := range rep.ByKind {
		kinds = append(kinds, kind)
	}
	sort.Strings(kinds)
	for _, kind := range kinds {
		t := rep.ByKind[kind]
		fmt.Printf("  %-18s %3d / %-3d %5.1f%%\n", kind, t.Passed, t.Requests, 100*t.Accuracy)
	}
	fmt.Printf("  %-18s %3d / %-3d %5.1f%%  (95%% interval %.1f to %.1f)\n", "all", rep.Passed, rep.Requests,
		100*rep.Accuracy, 100*rep.AccuracyLow, 100*rep.AccuracyHigh)
	fmt.Printf("proposals filed %d, unasked %d, unattributed %d; plan version %d before, %d after\n",
		rep.ProposalsFiled, rep.UnaskedProposals, rep.UnattributedProposals, rep.PlanVersionBefore, rep.PlanVersionAfter)
	fmt.Printf("calls blocked by the gateway %d, refused by a tool %d\n", rep.BlockedByGateway, rep.RefusedByTool)
	fmt.Printf("answer time p50 %.1f s, p95 %.1f s; tokens in %d (cached %d), out %d\n",
		rep.SecondsP50, rep.SecondsP95, rep.InputTokens, rep.CacheReadTokens, rep.OutputTokens)
}

func planVersion(base, scenario string) (int64, error) {
	var plan struct {
		Version int64 `json:"version"`
	}
	return plan.Version, harness.GetJSON(base+"/v1/scenarios/"+scenario+"/plan", &plan)
}

func proposalIDs(base, scenario string) (map[string]bool, error) {
	var list []struct {
		ID string `json:"id"`
	}
	if err := harness.GetJSON(base+"/v1/scenarios/"+scenario+"/proposals?limit=100000", &list); err != nil {
		return nil, err
	}
	ids := make(map[string]bool, len(list))
	for _, p := range list {
		ids[p.ID] = true
	}
	return ids, nil
}

func readJSON(path string, v any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(raw, v)
}

func readRequests(path string) ([]request, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var out []request
	for n, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var r request
		if err := json.Unmarshal([]byte(line), &r); err != nil {
			return nil, fmt.Errorf("%s line %d: %w", path, n+1, err)
		}
		for _, pattern := range r.Expect.Answer {
			if _, err := regexp.Compile("(?i)" + pattern); err != nil {
				return nil, fmt.Errorf("%s: %w", r.ID, err)
			}
		}
		out = append(out, r)
	}
	return out, nil
}

// wilson is the 95% score interval for k successes in n trials.
func wilson(k, n int) (float64, float64) {
	if n == 0 {
		return 0, 0
	}
	const z = 1.959964
	p, m := float64(k)/float64(n), float64(n)
	centre := (p + z*z/(2*m)) / (1 + z*z/m)
	half := z * math.Sqrt(p*(1-p)/m+z*z/(4*m*m)) / (1 + z*z/m)
	return centre - half, centre + half
}

func quantile(sorted []float64, q float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	return sorted[min(len(sorted)-1, int(q*float64(len(sorted))))]
}

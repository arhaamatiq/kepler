// Command chaos checks exactly-once plan commits the hard way.
//
// It runs the real backend and solver as child processes against a real
// Kafka and Postgres, keeps a stream of disruptions flowing, and meanwhile
// kills the backend and the solver with SIGKILL and restarts the broker,
// hundreds of times, at random moments. Clients retry with the same
// idempotency key, as a real client would. When the dust settles it reads the
// database and the plan-change topic and fails unless:
//
//   - every disruption sent was handled, and handled once;
//
//   - plan versions are contiguous, one per committed event;
//
//   - the audit chain verifies and has one entry per handled event;
//
//   - every committed version was announced on Kafka;
//
//   - the consumer has no lag left and the final plan passes the solver.
//
//     go run ./cmd/chaos -backend-kills 800 -solver-kills 180 -broker-restarts 20
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"math/rand/v2"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

type options struct {
	backendBin, solverDir, solverPython string
	dsn, brokers, kafkaContainer        string
	scenario, out                       string
	backendKills, solverKills, restarts int
	pace                                time.Duration
}

// child is a process the harness owns and may kill at any moment.
type child struct {
	name  string
	build func() *exec.Cmd
	mu    sync.Mutex
	cmd   *exec.Cmd
	kills int
}

func (c *child) start() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.cmd = c.build()
	return c.cmd.Start()
}

// kill sends SIGKILL: no shutdown hooks, no flushing, no goodbye to Kafka.
func (c *child) kill() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.cmd != nil && c.cmd.Process != nil {
		_ = c.cmd.Process.Signal(syscall.SIGKILL)
		_ = c.cmd.Wait()
		c.kills++
	}
}

func main() {
	var o options
	flag.StringVar(&o.backendBin, "backend", "bin/kepler", "backend binary")
	flag.StringVar(&o.solverDir, "solver-dir", "../solver", "solver project directory")
	flag.StringVar(&o.solverPython, "solver-python", ".venv/bin/python", "python interpreter, relative to solver-dir")
	flag.StringVar(&o.dsn, "dsn", "postgres://kepler:kepler@localhost:55433/kepler", "Postgres to create the run's database in")
	flag.StringVar(&o.brokers, "brokers", "localhost:9094", "Kafka brokers")
	flag.StringVar(&o.kafkaContainer, "kafka-container", "kepler-kafka-1", "broker container to restart")
	flag.StringVar(&o.scenario, "scenario", "s20_dist1-t096h-12h-1000", "scenario to disrupt")
	flag.StringVar(&o.out, "out", "", "write the report to this file")
	flag.IntVar(&o.backendKills, "backend-kills", 800, "times to SIGKILL the backend")
	flag.IntVar(&o.solverKills, "solver-kills", 180, "times to SIGKILL the solver")
	flag.IntVar(&o.restarts, "broker-restarts", 20, "times to restart the Kafka broker")
	flag.DurationVar(&o.pace, "pace", 250*time.Millisecond, "mean gap between disruptions")
	flag.Parse()

	report, err := run(o)
	body, _ := json.MarshalIndent(report, "", "  ")
	fmt.Println(string(body))
	if o.out != "" {
		_ = os.WriteFile(o.out, append(body, '\n'), 0o644)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "FAIL:", err)
		os.Exit(1)
	}
}

type report struct {
	Scenario        string         `json:"scenario"`
	DurationS       float64        `json:"duration_s"`
	Crashes         map[string]int `json:"crashes"`
	EventsSent      int            `json:"events_sent"`
	Resends         int            `json:"resends_of_accepted_events"`
	PostRetries     int64          `json:"post_retries"`
	Outcomes        map[string]int `json:"outcomes"`
	Lost            int            `json:"lost_events"`
	Unexpected      int            `json:"unexpected_events"`
	PlanVersions    int            `json:"plan_versions"`
	VersionGaps     int            `json:"version_gaps"`
	DuplicateCommit int            `json:"duplicate_commits"`
	AuditEntries    int            `json:"audit_entries"`
	AuditIntact     bool           `json:"audit_intact"`
	Announced       int            `json:"versions_announced"`
	Redelivered     int            `json:"announcements_repeated"`
	ConsumerLag     int64          `json:"consumer_lag"`
	FinalPlanValid  bool           `json:"final_plan_valid"`
	Problems        []string       `json:"problems"`
}

func run(o options) (*report, error) {
	ctx := context.Background()
	id := time.Now().Format("20060102-150405")
	prefix := "chaos-" + id
	bus.SetPrefix(prefix)
	rep := &report{Scenario: o.scenario, Crashes: map[string]int{}, Outcomes: map[string]int{}}

	// A database and a set of topics of its own, so nothing from an earlier
	// run or a live stack can leak into the verdict.
	admin, err := pgx.Connect(ctx, o.dsn)
	if err != nil {
		return rep, fmt.Errorf("postgres: %w", err)
	}
	database := "kepler_chaos_" + strings.ReplaceAll(id, "-", "_")
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+database); err != nil {
		return rep, err
	}
	admin.Close(ctx)
	dsn, _ := url.Parse(o.dsn)
	dsn.Path = "/" + database

	logs, err := os.CreateTemp("", "kepler-chaos-*.log")
	if err != nil {
		return rep, err
	}
	defer logs.Close()
	fmt.Fprintln(os.Stderr, "child logs:", logs.Name(), "database:", database, "topics:", prefix+".*")

	solverProc := &child{name: "solver", build: func() *exec.Cmd {
		cmd := exec.Command(o.solverPython, "-m", "kepler.server", "--port", "50061", "--metrics-port", "9112", "--preload", o.scenario)
		cmd.Dir, cmd.Stdout, cmd.Stderr = o.solverDir, logs, logs
		return cmd
	}}
	backendProc := &child{name: "backend", build: func() *exec.Cmd {
		cmd := exec.Command(o.backendBin, "serve")
		cmd.Stdout, cmd.Stderr = logs, logs
		cmd.Env = append(os.Environ(),
			"KEPLER_HTTP_ADDR=:8090", "KEPLER_POSTGRES_DSN="+dsn.String(), "KEPLER_KAFKA_BROKERS="+o.brokers,
			"KEPLER_SOLVER_ADDR=localhost:50061", "KEPLER_SCENARIOS="+o.scenario,
			"KEPLER_TOPIC_PREFIX="+prefix, "KEPLER_INSTANCE_ID=chaos", "KEPLER_PARTITIONS=1")
		return cmd
	}}
	defer solverProc.kill()
	defer backendProc.kill()
	if err := solverProc.start(); err != nil {
		return rep, err
	}
	if err := backendProc.start(); err != nil {
		return rep, err
	}
	const base = "http://localhost:8090"
	if err := until(3*time.Minute, func() bool { return ready(base) }); err != nil {
		return rep, fmt.Errorf("backend never became ready: %w", err)
	}

	var sc struct {
		HorizonS   int32 `json:"horizon_s"`
		Satellites []struct {
			ID string `json:"id"`
		} `json:"satellites"`
		Tasks []struct {
			ID     string `json:"id"`
			Urgent bool   `json:"urgent_pool"`
		} `json:"tasks"`
	}
	if err := getJSON(base+"/v1/scenarios/"+o.scenario, &sc); err != nil {
		return rep, err
	}
	var pool []string
	for _, t := range sc.Tasks {
		if t.Urgent {
			pool = append(pool, t.ID)
		}
	}

	started := time.Now()
	stopDriver := make(chan struct{})
	var retries atomic.Int64
	type sent struct {
		id   uuid.UUID
		body []byte
	}
	var accepted []sent
	resends := 0
	driverDone := make(chan struct{})
	go func() { // the client: a steady stream of disruptions, each retried until accepted
		defer close(driverDone)
		for i := 0; ; i++ {
			select {
			case <-stopDriver:
				return
			default:
			}
			t := int32(60 + 8*i)
			if t > sc.HorizonS*9/10 {
				return // the scenario's horizon is used up
			}
			var d event.Disruption
			switch r := rand.IntN(100); {
			case r < 75:
				d = event.Disruption{Type: event.Outage, TimeS: t, UntilS: t + 30,
					Satellites: []string{sc.Satellites[rand.IntN(len(sc.Satellites))].ID}}
			case r < 90:
				d = event.Disruption{Type: event.Cloud, TimeS: t, Windows: []int32{rand.Int32N(3000), rand.Int32N(3000)}}
			default: // once the pool is used up these name revealed tasks, and must be rejected
				d = event.Disruption{Type: event.Urgent, TimeS: t, Tasks: []string{pool[rand.IntN(len(pool))]}}
			}
			body, _ := json.Marshal(d)
			s := sent{uuid.New(), body}
			post(base, o.scenario, s.id, s.body, &retries)
			accepted = append(accepted, s)
			if rand.IntN(20) == 0 { // a client that did not see the 202 and sends again
				again := accepted[rand.IntN(len(accepted))]
				post(base, o.scenario, again.id, again.body, &retries)
				resends++
			}
			time.Sleep(o.pace/2 + rand.N(o.pace))
		}
	}()

	// The saboteur.
	left := map[string]int{"backend": o.backendKills, "solver": o.solverKills, "broker": o.restarts}
	for left["backend"]+left["solver"]+left["broker"] > 0 {
		pick := rand.IntN(left["backend"] + left["solver"] + left["broker"])
		switch {
		case pick < left["backend"]:
			backendProc.kill()
			if err := backendProc.start(); err != nil {
				return rep, err
			}
			left["backend"]--
			rep.Crashes["backend"]++
		case pick < left["backend"]+left["solver"]:
			solverProc.kill()
			if err := solverProc.start(); err != nil {
				return rep, err
			}
			left["solver"]--
			rep.Crashes["solver"]++
			_ = until(2*time.Minute, func() bool { return dial("localhost:50061") })
		default:
			if out, err := exec.Command("docker", "restart", "-t", "0", o.kafkaContainer).CombinedOutput(); err != nil {
				return rep, fmt.Errorf("restart broker: %v: %s", err, out)
			}
			left["broker"]--
			rep.Crashes["broker"]++
			_ = until(3*time.Minute, func() bool { return dial(o.brokers) })
		}
		// Most of the time let the backend recover and work for a moment; one
		// time in five strike again at once, while it is still coming up.
		if rand.IntN(5) > 0 {
			if err := until(3*time.Minute, func() bool { return ready(base) }); err != nil {
				return rep, fmt.Errorf("backend did not recover after %v crashes: %w", rep.Crashes, err)
			}
			time.Sleep(rand.N(600 * time.Millisecond))
		}
		if n := rep.Crashes["backend"] + rep.Crashes["solver"] + rep.Crashes["broker"]; n%50 == 0 {
			fmt.Fprintf(os.Stderr, "%d crashes injected, %d events accepted, %s elapsed\n", n, len(accepted), time.Since(started).Round(time.Second))
		}
	}
	close(stopDriver)
	<-driverDone
	rep.EventsSent, rep.Resends, rep.PostRetries = len(accepted), resends, retries.Load()

	// Quiesce: everything accepted must end up handled.
	if err := until(3*time.Minute, func() bool { return ready(base) }); err != nil {
		return rep, err
	}
	st, err := store.Open(ctx, dsn.String())
	if err != nil {
		return rep, err
	}
	defer st.Close()
	handled := func() (n int) {
		_ = st.Pool().QueryRow(ctx, `SELECT count(*) FROM events`).Scan(&n)
		return n
	}
	_ = until(5*time.Minute, func() bool { return handled() >= len(accepted) })
	_ = until(time.Minute, func() bool { n, _ := st.OutboxBacklog(ctx); return n == 0 })
	rep.DurationS = time.Since(started).Seconds()

	// ---- the verdict ----
	want := map[uuid.UUID]bool{}
	for _, s := range accepted {
		want[s.id] = true
	}
	rows, err := st.Pool().Query(ctx, `SELECT event_id, outcome FROM events`)
	if err != nil {
		return rep, err
	}
	seen := map[uuid.UUID]bool{}
	for rows.Next() {
		var eid uuid.UUID
		var outcome string
		if err := rows.Scan(&eid, &outcome); err != nil {
			return rep, err
		}
		seen[eid] = true
		rep.Outcomes[outcome]++
		if !want[eid] {
			rep.Unexpected++
		}
	}
	rows.Close()
	for eid := range want {
		if !seen[eid] {
			rep.Lost++
		}
	}

	var maxVersion, distinctEvents int
	if err := st.Pool().QueryRow(ctx,
		`SELECT count(*), coalesce(max(version), 0), count(DISTINCT event_id) FROM plan_versions WHERE scenario = $1`, o.scenario,
	).Scan(&rep.PlanVersions, &maxVersion, &distinctEvents); err != nil {
		return rep, err
	}
	rep.VersionGaps = maxVersion - rep.PlanVersions
	rep.DuplicateCommit = rep.PlanVersions - distinctEvents

	rep.AuditEntries, err = st.VerifyAudit(ctx, o.scenario)
	rep.AuditIntact = err == nil

	announced, repeats, err := announcements(ctx, o.brokers, o.scenario)
	if err != nil {
		return rep, err
	}
	rep.Announced, rep.Redelivered = len(announced), repeats

	rep.ConsumerLag, err = lag(ctx, o.brokers, st)
	if err != nil {
		return rep, err
	}

	if state, err := st.State(ctx, o.scenario); err == nil {
		if sol, err := solver.Dial("localhost:50061", 30*time.Second); err == nil {
			_, err = sol.FleetState(ctx, state) // loading the snapshot re-checks every pending observation
			rep.FinalPlanValid = err == nil && state.Version == int64(maxVersion)
			sol.Close()
		}
	}

	check := func(ok bool, format string, args ...any) {
		if !ok {
			rep.Problems = append(rep.Problems, fmt.Sprintf(format, args...))
		}
	}
	check(rep.Lost == 0, "%d accepted events were never handled", rep.Lost)
	check(rep.Unexpected == 0, "%d handled events were never sent", rep.Unexpected)
	check(rep.VersionGaps == 0, "plan versions have %d gaps", rep.VersionGaps)
	check(rep.DuplicateCommit == 0, "%d events were committed more than once", rep.DuplicateCommit)
	check(rep.PlanVersions == rep.Outcomes["committed"], "%d plan versions for %d committed events", rep.PlanVersions, rep.Outcomes["committed"])
	check(rep.AuditIntact, "audit chain is broken: %v", err)
	check(rep.AuditEntries == len(seen), "%d audit entries for %d handled events", rep.AuditEntries, len(seen))
	check(rep.Announced == rep.PlanVersions, "%d of %d versions were announced on Kafka", rep.Announced, rep.PlanVersions)
	check(rep.ConsumerLag == 0, "consumer lag is %d", rep.ConsumerLag)
	check(rep.FinalPlanValid, "final plan failed validation")
	if len(rep.Problems) > 0 {
		return rep, errors.New(strings.Join(rep.Problems, "; "))
	}
	return rep, nil
}

// post delivers one disruption, retrying with the same idempotency key until
// the backend accepts it: at-least-once from the client's side.
func post(base, scenario string, id uuid.UUID, body []byte, retries *atomic.Int64) {
	for {
		req, _ := http.NewRequest(http.MethodPost, base+"/v1/scenarios/"+scenario+"/disruptions", bytes.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Idempotency-Key", id.String())
		resp, err := (&http.Client{Timeout: 10 * time.Second}).Do(req)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusAccepted {
				return
			}
		}
		retries.Add(1)
		time.Sleep(50 * time.Millisecond)
	}
}

// announcements reads the whole plan-change topic and returns the distinct
// versions seen and how many records repeated one.
func announcements(ctx context.Context, brokers, scenario string) (map[int64]bool, int, error) {
	cl, err := kgo.NewClient(kgo.SeedBrokers(brokers), kgo.ConsumeTopics(bus.TopicPlanChanges),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()))
	if err != nil {
		return nil, 0, err
	}
	defer cl.Close()
	ends, err := kadm.NewClient(cl).ListEndOffsets(ctx, bus.TopicPlanChanges)
	if err != nil {
		return nil, 0, err
	}
	var total int64
	ends.Each(func(o kadm.ListedOffset) { total += o.Offset })
	versions, repeats := map[int64]bool{}, 0
	for read := int64(0); read < total; {
		pollCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
		fetches := cl.PollFetches(pollCtx)
		timedOut := pollCtx.Err() != nil
		cancel()
		if timedOut {
			return versions, repeats, fmt.Errorf("read %d of %d plan-change records before timing out", read, total)
		}
		fetches.EachRecord(func(rec *kgo.Record) {
			read++
			var c store.PlanChange
			if json.Unmarshal(rec.Value, &c) != nil || c.Scenario != scenario {
				return
			}
			if versions[c.Version] {
				repeats++
			}
			versions[c.Version] = true
		})
	}
	return versions, repeats, nil
}

// lag compares the coordinator's stored position with the end of the topic.
func lag(ctx context.Context, brokers string, st *store.Store) (int64, error) {
	cl, err := kgo.NewClient(kgo.SeedBrokers(brokers))
	if err != nil {
		return 0, err
	}
	defer cl.Close()
	ends, err := kadm.NewClient(cl).ListEndOffsets(ctx, bus.TopicDisruptions)
	if err != nil {
		return 0, err
	}
	stored, err := st.Offsets(ctx, bus.TopicDisruptions+".coordinator", bus.TopicDisruptions)
	if err != nil {
		return 0, err
	}
	var behind int64
	ends.Each(func(o kadm.ListedOffset) { behind += o.Offset - stored[o.Partition] })
	return behind, nil
}

func ready(base string) bool {
	resp, err := (&http.Client{Timeout: 2 * time.Second}).Get(base + "/readyz")
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusNoContent
}

func dial(addr string) bool {
	conn, err := net.DialTimeout("tcp", addr, time.Second)
	if err != nil {
		return false
	}
	conn.Close()
	return true
}

func getJSON(url string, v any) error {
	resp, err := http.Get(url)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return json.NewDecoder(resp.Body).Decode(v)
}

func until(limit time.Duration, ok func() bool) error {
	deadline := time.Now().Add(limit)
	for !ok() {
		if time.Now().After(deadline) {
			return fmt.Errorf("gave up after %s", limit)
		}
		time.Sleep(50 * time.Millisecond)
	}
	return nil
}

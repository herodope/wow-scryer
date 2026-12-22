package main

// Bulk mode: rank gear sets on upstream's Batch ranking (sim/core/bulk).
//
// stdin holds one BulkRequest. Lane 0 is the baseline job and lanes 1..C the candidate jobs, each built like a batch
// job (build) and run in blocks of 100 iterations at the request's seed (core.RunLanes: block k at seed + 100·k, so
// every lane sees the same random streams). After every round the ranked metric's values go to upstream's ranking
// session (bulk.BulkRankingOpen / BulkRankingDecide), which decides which lanes leave and when the run ends, exactly as
// the site's Batch does. This harness keeps, for every lane, the sums of DPS, HPS, TPS, DTPS and TMI and their paired
// differences to the baseline over the iterations both ran, so each row carries every metric's Δ and its paired
// standard error, not only the ranked one's.
//
// With rankToBaseline every candidate is a row and leaves once its difference to the baseline is clear
// (BulkRankingSettleZ = 3 paired standard errors) or measured to the tie margin (Target ± percent of the lower mean,
// 0.1 % with a count); the baseline runs on until it meets the Target ± (or the count). Without it the topResults best
// rows (0: every candidate) run together until their adjacent pairs settle. Every lane stops at the cap,
// BulkRankingMaxIterations (40,000) or lower for many rows.
//
// stdout: JSON lines {"Progress": {...}} while it runs, then one {"Result": {...}}.
//
// Known differences from the site's Batch: the site swaps a Dense sharpening stone or weightstone to fit each lane's
// weapon (adjustCandidateImbues); this harness runs each lane's consumables as its job gives them.

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"sync"
	"time"

	"github.com/wowsims/forever/sim/core"
	"github.com/wowsims/forever/sim/core/bulk"
	"github.com/wowsims/forever/sim/core/proto"
	"github.com/wowsims/forever/sim/core/rounds"
	"github.com/wowsims/forever/sim/core/simsignals"
	googleProto "google.golang.org/protobuf/proto"
)

type BulkRequest struct {
	Baseline       Job     `json:"baseline"`
	Candidates     []Job   `json:"candidates"`
	Metric         string  `json:"metric"` // proto.PrecisionMetric name; the ranked metric
	RankToBaseline bool    `json:"rankToBaseline"`
	TopResults     int32   `json:"topResults"`     // without rankToBaseline: the shown rows; 0 = every candidate
	TargetErrorPct float64 `json:"targetErrorPct"` // above 0: Target ± in percent of the mean; else iterations
	Iterations     int32   `json:"iterations"`
	Seed           int64   `json:"seed"` // not 0
}

// One metric of a lane over its own iterations.
type MetricStat struct {
	Mean   float64
	Sd     float64 // per iteration
	Diff   float64 // mean paired difference, lane - baseline; 0 for the baseline
	DiffSe float64 // standard error of Diff (1 σ); 0 when the difference has no spread
}

type LaneOut struct {
	Name       string
	Iterations int32
	TieGroup   int32                  `json:",omitempty"` // as BulkGearResult.tie_group; rows only
	Metrics    map[string]*MetricStat // Dps, Hps, Tps, Dtps, Tmi
	Cod        float64                // chance of death over the lane's iterations
	Final      []float64
	Gear       []float64
	Sets       []string
	Items      []Item
}

type Skipped struct {
	Name string
	Err  string
}

type BulkOut struct {
	Metric           string
	Seed             int64
	TargetErrorPct   float64 `json:",omitempty"`
	ObservedErrorPct float64 `json:",omitempty"` // the widest 95 % ± among the lanes that finish on the target
	Iterations       int32   `json:",omitempty"` // the count, without a target
	MaxIterations    int32   // the cap per lane
	Workers          int
	Seconds          float64
	Baseline         *LaneOut   `json:",omitempty"`
	Rows             []*LaneOut // rank order
	Dropped          int        `json:",omitempty"` // candidates that left before the shown rows were known
	Skipped          []Skipped  `json:",omitempty"` // candidates whose request failed before any sim
	Err              string     `json:",omitempty"`
}

type BulkProgress struct {
	Completed, Total, Projected int64
	LanesDone, Lanes            int32
	Step                        string
	ErrorPct                    float64 `json:",omitempty"`
	SettledPairs, TotalPairs    int32   `json:",omitempty"`
}

var metricNames = [5]string{"Dps", "Hps", "Tps", "Dtps", "Tmi"} // rounds.Metrics order

type laneBlock struct {
	values rounds.MetricValues
	cod    float64
}

type laneAcc struct {
	sums   [5]rounds.Sums
	diff   [5]rounds.Sums
	codSum float64 // chance of death × iterations, per block
}

// rankRule hands each round to the ranking session and keeps every metric per lane.
type rankRule struct {
	session   string
	metricIdx int
	acc       []laneAcc
	last      *proto.BulkRankingDecideResult
	result    *proto.BulkSimResult
	err       *proto.ErrorOutcome
}

func (r *rankRule) Extract(_ int32, result *proto.RaidSimResult) laneBlock {
	return laneBlock{values: rounds.MetricValuesOf(result), cod: result.RaidMetrics.Parties[0].Players[0].ChanceOfDeath}
}

func (r *rankRule) Decide(round int32, live []int32, blocks []laneBlock) rounds.Decision {
	if len(live) == 0 || live[0] != 0 {
		r.err = &proto.ErrorOutcome{Message: fmt.Sprintf("round %d has no baseline block; lanes %v", round, live)}
		return rounds.Decision{Leave: live, End: true}
	}
	base := blocks[0].values
	req := &proto.BulkRankingDecideRequest{Session: r.session, Round: round}
	for i, lane := range live {
		b := blocks[i]
		a := &r.acc[lane]
		n := len(b.values[0])
		for k := range metricNames {
			for _, v := range b.values[k] {
				a.sums[k].Add(v)
			}
			if lane > 0 {
				a.diff[k].AddDifferences(b.values[k], base[k])
			}
		}
		a.codSum += b.cod * float64(n)
		req.Blocks = append(req.Blocks, &proto.BulkRankingBlock{Lane: lane, Values: b.values[r.metricIdx]})
	}
	res := bulk.BulkRankingDecide(req)
	if res.Error != nil {
		r.err = res.Error
		return rounds.Decision{Leave: live, End: true}
	}
	r.last = res
	if res.End {
		r.result = res.Result
	}
	return rounds.Decision{Leave: res.Leave, End: res.End, ProjectedIterations: res.ProjectedIterations}
}

func (r *rankRule) lane(lane int32, name string, o *Out, base bool) *LaneOut {
	a := &r.acc[lane]
	out := &LaneOut{Name: name, Iterations: int32(a.sums[0].N), Metrics: map[string]*MetricStat{},
		Final: o.Final, Gear: o.Gear, Sets: o.Sets, Items: o.Items}
	for k, m := range metricNames {
		s := &MetricStat{}
		if a.sums[k].N > 0 {
			s.Mean, s.Sd = a.sums[k].Mean(), a.sums[k].Stdev()
		}
		if !base && a.diff[k].N > 0 {
			s.Diff, s.DiffSe = a.diff[k].Mean(), a.diff[k].HalfWidth(1)
		}
		out.Metrics[m] = s
	}
	if a.sums[0].N > 0 {
		out.Cod = a.codSum / float64(a.sums[0].N)
	}
	return out
}

func bulkMain(workers int) {
	enc := json.NewEncoder(os.Stdout)
	var encMu sync.Mutex
	emit := func(v any) {
		encMu.Lock()
		defer encMu.Unlock()
		enc.Encode(v)
	}
	out := runBulk(workers, emit)
	emit(map[string]any{"Result": out})
}

func runBulk(workers int, emit func(any)) (out *BulkOut) {
	started := time.Now()
	out = &BulkOut{Workers: workers}
	defer func() {
		if r := recover(); r != nil {
			out.Err = fmt.Sprint(r)
		}
		out.Seconds = math.Round(time.Since(started).Seconds()*10) / 10
	}()
	var req BulkRequest
	if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil {
		out.Err = "bad bulk request JSON: " + err.Error()
		return
	}
	metric, err := precisionMetric(req.Metric)
	if err != nil {
		out.Err = err.Error()
		return
	}
	out.Metric, out.Seed = metric.String(), req.Seed
	if req.Seed == 0 {
		out.Err = "a bulk request needs a seed other than 0"
		return
	}

	// Lane 0 and the candidates whose requests build; a candidate that fails is skipped, not the run.
	var baseOut Out
	baseReq, err := build(req.Baseline, &baseOut)
	if err != nil {
		out.Err = "baseline: " + err.Error()
		return
	}
	lanes := []*proto.RaidSimRequest{baseReq}
	laneOuts := []*Out{&baseOut}
	names := []string{req.Baseline.Name}
	for _, j := range req.Candidates {
		var o Out
		cr, err := buildRecovered(j, &o)
		if err != nil {
			out.Skipped = append(out.Skipped, Skipped{Name: j.Name, Err: err.Error()})
			continue
		}
		lanes = append(lanes, cr)
		laneOuts = append(laneOuts, &o)
		names = append(names, j.Name)
	}
	for _, lr := range lanes {
		lr.SimOptions.RandomSeed = req.Seed
		lr.SimOptions.SaveAllValues = true
		lr.SimOptions.Debug, lr.SimOptions.DebugFirstIteration = false, false
		lr.SimOptions.Precision = nil
	}

	// The ranking's own request: the baseline's, with the finish rule, and each candidate's gear.
	open := &proto.BulkSimRequest{
		BaseRequest:    cloneRequest(baseReq),
		RankToBaseline: req.RankToBaseline,
		TopResults:     req.TopResults,
		AllResults:     !req.RankToBaseline && req.TopResults <= 0,
		RankingMetric:  metric,
	}
	so := open.BaseRequest.SimOptions
	so.Iterations, so.Precision = req.Iterations, nil
	if req.TargetErrorPct > 0 {
		so.Precision = &proto.SimPrecision{TargetErrorPct: req.TargetErrorPct, Metric: metric}
		out.TargetErrorPct = req.TargetErrorPct
	} else {
		out.Iterations = req.Iterations
	}
	for i := 1; i < len(lanes); i++ {
		open.Candidates = append(open.Candidates, &proto.BulkGearCandidate{Index: int32(i), Gear: lanes[i].Raid.Parties[0].Players[0].Equipment})
	}
	session := fmt.Sprintf("bisrun-%d-%d", os.Getpid(), time.Now().UnixNano())
	opened := bulk.BulkRankingOpen(&proto.BulkRankingOpenRequest{Session: session, Request: open, Workers: int32(workers)})
	if opened.Error != nil {
		out.Err = opened.Error.Message
		return
	}
	defer bulk.BulkRankingClose(&proto.BulkRankingCloseRequest{Session: session})
	out.MaxIterations = opened.MaxIterations

	rule := &rankRule{session: session, metricIdx: rounds.MetricIndex(metric), acc: make([]laneAcc, len(lanes))}
	var lastEmit time.Time
	onProgress := func(p rounds.Progress) {
		if time.Since(lastEmit) < time.Second && p.LanesDone < p.Lanes {
			return
		}
		lastEmit = time.Now()
		bp := BulkProgress{Completed: p.Completed, Total: p.Total, Projected: p.Projected, LanesDone: p.LanesDone, Lanes: p.Lanes,
			Step: opened.Step.String()}
		if l := rule.last; l != nil {
			bp.Step, bp.ErrorPct, bp.SettledPairs, bp.TotalPairs = l.Step.String(), l.ErrorPct, l.SettledPairs, l.TotalPairs
		}
		emit(map[string]any{"Progress": bp})
	}
	if e := core.RunLanes(core.RunLanesOptions[laneBlock]{
		LaneCount:     int32(len(lanes)),
		LaneRequest:   func(lane int32) *proto.RaidSimRequest { return cloneRequest(lanes[lane]) },
		MaxIterations: opened.MaxIterations,
		Workers:       workers,
		Rule:          rule,
		OnProgress:    onProgress,
		InitialTotal:  opened.ProjectedIterations,
		Signals:       simsignals.CreateSignals(),
	}); e != nil {
		out.Err = e.Message
		return
	}
	if rule.err != nil {
		out.Err = rule.err.Message
		return
	}
	res := rule.result
	if res == nil {
		out.Err = "the ranking ended without a result"
		return
	}
	if res.Error != nil {
		out.Err = res.Error.Message
		return
	}
	out.Baseline = rule.lane(0, names[0], laneOuts[0], true)
	for _, row := range res.TopResults {
		lane := row.CandidateIndex
		lo := rule.lane(lane, names[lane], laneOuts[lane], false)
		lo.TieGroup = row.TieGroup
		// The ranked metric's row as upstream's ranking reads it.
		m := lo.Metrics[metricNames[rule.metricIdx]]
		m.Diff, m.DiffSe = row.PairedDiffToBaseline, row.PairedErrorToBaseline
		out.Rows = append(out.Rows, lo)
	}
	out.Dropped = len(lanes) - 1 - len(out.Rows)
	for _, s := range res.StepMetrics {
		if s.Step == proto.BulkRankingStep_BulkRankingStepSort {
			out.ObservedErrorPct = s.ObservedErrorPct
		}
	}
	if out.TargetErrorPct > 0 && out.ObservedErrorPct == 0 {
		out.ObservedErrorPct = rounds.ErrorPct(rule.acc[0].sums[rule.metricIdx])
	}
	return
}

// build, with a panic in the sim's setup returned as the job's error, as batch mode's run does.
func buildRecovered(j Job, o *Out) (req *proto.RaidSimRequest, err error) {
	defer func() {
		if r := recover(); r != nil {
			req, err = nil, fmt.Errorf("%v", r)
		}
	}()
	return build(j, o)
}

func cloneRequest(r *proto.RaidSimRequest) *proto.RaidSimRequest {
	return googleProto.Clone(r).(*proto.RaidSimRequest)
}

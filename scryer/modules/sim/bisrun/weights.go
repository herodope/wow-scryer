package main

// Weights mode: stat weights on upstream's own stat weights run (core.StatWeightsAsync, sim/core/statweight.go).
//
// stdin holds one WeightsRequest. Its job is built like a batch job (build) and becomes the StatWeightsRequest's
// player, raid and encounter. Upstream runs the baseline and, per stat, a run below and above it (±10 points; armor
// ±100; a rating the step that buys 1 %; hit, expertise, spell penetration and HP5 above only) as lanes at common
// seeds, and each weight is the mean paired difference per point over both sides. With a target every stat runs until
// its EP's 90 % ± in the targeted metrics is at most epCi (EP of the reference stat), from 500 iterations per side up to
// maxMultiplier × 500; without one every side runs half the request's iterations.
//
// stdout: JSON lines {"Progress": {...}} while it runs, then one {"Result": {...}}. The result holds, per stat weighed,
// each metric's weight per point and its per-iteration standard deviation (the standard error is Stdev/√Samples), and
// a baseline sim of the job at the same seed, run to baseTargetPct on baseMetric, for the metrics the weights are
// measured at.

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"sync"
	"time"

	"github.com/wowsims/forever/sim/core"
	"github.com/wowsims/forever/sim/core/proto"
	googleProto "google.golang.org/protobuf/proto"
)

type WeightsTarget struct {
	EpCi          float64  `json:"epCi"`          // the 90 % ± of each EP to reach, in EP of the reference stat
	Metrics       []string `json:"metrics"`       // proto.StatWeightsTargetMetric names; empty: DPS
	MaxMultiplier int32    `json:"maxMultiplier"` // cap per side: this × 500 iterations; 0: no cap
}

type WeightsRequest struct {
	Job          Job            `json:"job"`
	Stats        []int32        `json:"stats"`        // proto.Stat indices to weigh
	EpReference  int32          `json:"epReference"`  // proto.Stat the DPS and TPS EPs divide by; always weighed
	HpsReference *int32         `json:"hpsReference"` // proto.Stat the HPS EP divides by; omitted: epReference
	Target       *WeightsTarget `json:"target"`       // nil: a fixed count
	Iterations   int32          `json:"iterations"`   // without a target: per stat, both sides together
	Seed         int64          `json:"seed"`         // not 0

	BaseTargetPct float64 `json:"baseTargetPct"` // the baseline sim's Target ±; 0: the iterations count
	BaseMetric    string  `json:"baseMetric"`    // proto.PrecisionMetric name
}

type WeightRow struct {
	Stat     int32              // proto.Stat index
	Samples  float64            // paired iterations over both sides; 0 when the runs repeat the baseline (a cap)
	StepLow  float64            `json:",omitempty"` // the step below the baseline; 0 for a stat weighed above only
	StepHigh float64            // the step above
	Weight   map[string]float64 // Dps, Hps, Tps, Dtps, Tmi: per point
	Stdev    map[string]float64 // per-iteration standard deviation of the weight's samples
}

type WeightsOut struct {
	Seed        int64
	Target      *WeightsTarget `json:",omitempty"`
	Iterations  int32          `json:",omitempty"` // without a target
	Dropped     []string       `json:",omitempty"` // targeted metrics whose reference weight could not be told from 0
	Rows        []WeightRow
	Base        *Out
	Seconds     float64 // the weights run
	BaseSeconds float64 // the baseline sim
	Err         string  `json:",omitempty"`
}

type WeightsProgress struct {
	Completed, Total int32
	ErrorCi          float64 `json:",omitempty"` // the widest EP ± among the stats still running
	StatsDone, Stats int
}

func weightsMain() {
	enc := json.NewEncoder(os.Stdout)
	var encMu sync.Mutex
	emit := func(v any) {
		encMu.Lock()
		defer encMu.Unlock()
		enc.Encode(v)
	}
	out := runWeights(emit)
	emit(map[string]any{"Result": out})
}

func runWeights(emit func(any)) (out *WeightsOut) {
	out = &WeightsOut{}
	defer func() {
		if r := recover(); r != nil {
			out.Err = fmt.Sprint(r)
		}
	}()
	var req WeightsRequest
	if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil {
		out.Err = "bad weights request JSON: " + err.Error()
		return
	}
	if req.Seed == 0 {
		out.Err = "a weights request needs a seed other than 0"
		return
	}
	out.Seed = req.Seed
	job := req.Job
	job.Seed, job.TargetErrorPct, job.PrintGear = req.Seed, 0, false
	var built Out
	base, err := build(job, &built)
	if err != nil {
		out.Err = err.Error()
		return
	}

	swr := &proto.StatWeightsRequest{
		Player:          base.Raid.Parties[0].Players[0],
		Raid:            base.Raid,
		Tanks:           base.Raid.Tanks,
		Encounter:       base.Encounter,
		SimOptions:      googleProto.Clone(base.SimOptions).(*proto.SimOptions),
		EpReferenceStat: proto.Stat(req.EpReference),
	}
	swr.HpsReferenceStat = swr.EpReferenceStat
	if req.HpsReference != nil {
		swr.HpsReferenceStat = proto.Stat(*req.HpsReference)
	}
	for _, s := range req.Stats {
		if _, ok := proto.Stat_name[s]; !ok {
			out.Err = fmt.Sprintf("unknown stat index %d", s)
			return
		}
		swr.StatsToWeigh = append(swr.StatsToWeigh, proto.Stat(s))
	}
	swr.SimOptions.Debug, swr.SimOptions.DebugFirstIteration = false, false
	if req.Target != nil {
		t := &proto.StatWeightsTarget{EpCi: req.Target.EpCi, MaxIterationMultiplier: req.Target.MaxMultiplier}
		for _, m := range req.Target.Metrics {
			v, ok := proto.StatWeightsTargetMetric_value[m]
			if !ok {
				out.Err = "unknown stat weights target metric " + m
				return
			}
			t.Metrics = append(t.Metrics, proto.StatWeightsTargetMetric(v))
		}
		swr.Target = t
		out.Target = req.Target
	} else {
		if req.Iterations < 2 {
			out.Err = "a weights request needs a target or at least 2 iterations"
			return
		}
		swr.SimOptions.Iterations = req.Iterations
		out.Iterations = req.Iterations
	}

	started := time.Now()
	res, err := statWeights(swr, emit)
	out.Seconds = math.Round(time.Since(started).Seconds()*10) / 10
	if err != nil {
		out.Err = err.Error()
		return
	}
	for _, m := range res.DroppedMetrics {
		out.Dropped = append(out.Dropped, m.String())
	}
	values := map[string]*proto.StatWeightValues{"Dps": res.Dps, "Hps": res.Hps, "Tps": res.Tps, "Dtps": res.Dtps, "Tmi": res.Tmi}
	at := func(u *proto.UnitStats, i int) float64 {
		if u == nil || i >= len(u.Stats) {
			return 0
		}
		return u.Stats[i]
	}
	for i := range res.StepAbove.GetStats() {
		high := at(res.StepAbove, i)
		if high == 0 {
			continue
		}
		row := WeightRow{Stat: int32(i), Samples: at(res.SampleCounts, i), StepLow: at(res.StepBelow, i), StepHigh: high,
			Weight: map[string]float64{}, Stdev: map[string]float64{}}
		for name, v := range values {
			row.Weight[name] = at(v.GetWeights(), i)
			row.Stdev[name] = at(v.GetWeightsStdev(), i)
		}
		out.Rows = append(out.Rows, row)
	}

	// The baseline the weights are measured at, as a single sim at the same seed.
	bj := job
	bj.Concurrent = true
	if req.BaseTargetPct > 0 {
		bj.TargetErrorPct, bj.TargetMetric = req.BaseTargetPct, req.BaseMetric
		if bj.Iterations <= 0 {
			bj.Iterations = 40000
		}
	} else if req.Iterations > 0 {
		bj.Iterations = req.Iterations
	}
	started = time.Now()
	b := run(bj)
	out.BaseSeconds = math.Round(time.Since(started).Seconds()*10) / 10
	out.Base = &b
	return
}

// statWeights runs upstream's stat weights run and reports its progress at most once a second.
func statWeights(swr *proto.StatWeightsRequest, emit func(any)) (*proto.StatWeightsResult, error) {
	id := fmt.Sprintf("bisrun-weights-%d-%d", os.Getpid(), time.Now().UnixNano())
	progress := make(chan *proto.ProgressMetrics, 64)
	core.StatWeightsAsync(swr, progress, id)
	var lastEmit time.Time
	for p := range progress {
		if r := p.FinalWeightResult; r != nil {
			if r.Error != nil {
				return nil, fmt.Errorf("%s", r.Error.Message)
			}
			return r, nil
		}
		if time.Since(lastEmit) < time.Second {
			continue
		}
		lastEmit = time.Now()
		wp := WeightsProgress{Completed: p.CompletedIterations, Total: p.TotalIterations, ErrorCi: p.PrecisionError, Stats: len(p.WeightStats)}
		for _, s := range p.WeightStats {
			if s.Done {
				wp.StatsDone++
			}
		}
		emit(map[string]any{"Progress": wp})
	}
	return nil, fmt.Errorf("the stat weights run ended without a result")
}

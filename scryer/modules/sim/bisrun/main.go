// Command bisrun is a batch harness over the wowsims/forever sim.
//
// Batch mode reads JSON-lines jobs on stdin and writes one JSON result per line on stdout, in completion order
// (match results to jobs by Name). Each job clones the base RaidSimRequest, applies its overrides to the first
// player and the encounter, then calls core.ComputeStats and, unless statsOnly, core.RunRaidSim in-process.
//
//	bisrun -base config/presets/prot_paladin.json [-workers N] < jobs.jsonl
//	bisrun bulk -base config/presets/prot_paladin.json [-workers N] < bulk.json
//	bisrun weights -base config/presets/prot_paladin.json < weights.json
//	bisrun preset vendor/forever/ui/specs/paladin/protection/defaults.siml > prot_paladin.json
//	bisrun preset sv_hunter.siml mm_hunter.siml > mm_hunter.json
//	bisrun preset fury_warrior.siml bis_fury.gear.json fury.apl.json > fury_warrior.json
//	bisrun tables [preset.json ...] > tables.json
//
// A job with targetErrorPct runs Target ± (SimOptions.precision): blocks until the named metric's 95 % ± is at most
// that percent of its mean, capped at the job's iterations.
//
// A job with actions also returns what each ability did (casts, damage and threat of a fight, on average), and one
// with castLog the sim's own log of one more fight, whose Casting lines name the rotation entry that cast.
//
// `bulk` ranks gear sets on upstream's Batch ranking (bulk.go): one baseline and candidate lanes at common seeds,
// decided round by round by the sim's own ranking rule, with every lane's DPS, TPS, DTPS and TMI kept.
//
// `weights` measures stat weights on upstream's stat weights run (weights.go): paired runs below and above the
// baseline per stat, to an EP ± target or a count, with every metric's weight and its spread.
//
// `tables` prints the sim's equip and race tables (sim/core/character_constants.go) as JSON, and for each preset
// named, its player's class and spec, so callers decide what a spec can equip from the sim's own rules.
//
// The base request is RaidSimRequest protojson, the format upstream's `wowsimcli sim --infile` reads, read strictly.
// `preset` builds that JSON from a full .siml setup the way the site's individual sim does, without the potions and
// conjured items the site adds for its APL; a setup whose encounter names no target gets the site's default fight.
// Each further file is laid over it in turn: a .siml or the site's .build.json is a build, laid over the way loading
// it on the site does (layBuild); a .gear.json or .apl.json, the site's preset gear and rotation files, replaces the
// gear or the rotation (layPart).
//
// Known behaviour of the sim this harness does not correct:
//   - ComputeStats GearStats includes base stats plus imbues. Callers subtract an empty-gear baseline; a main hand
//     also carries the preset's weapon oil.
//   - limitCategory is not enforced: the sim equips two items of one limit category. Callers enforce it.
//   - ItemSpec.enchant is an enchant effectId; one effectId can serve several slots.
//
// One thing it does correct: a job's Dense sharpening stone or weightstone becomes the one its weapon takes (fitStones).
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"

	"github.com/wowsims/forever/sim"
	"github.com/wowsims/forever/sim/core"
	"github.com/wowsims/forever/sim/core/proto"
	"github.com/wowsims/forever/sim/siml"
	"google.golang.org/protobuf/encoding/protojson"
	googleProto "google.golang.org/protobuf/proto"
)

const numSlots = 17

type Item struct {
	Slot    int   `json:"slot"`
	ID      int32 `json:"id"`
	Enchant int32 `json:"enchant"`
	Suffix  int32 `json:"suffix"`
}

type Job struct {
	Name string `json:"name"`
	Base string `json:"base"` // RaidSimRequest JSON path; empty = the -base file

	Gear  string `json:"gear"`  // .gear.siml text, applied before items
	Items []Item `json:"items"` // per-slot overrides
	Full  bool   `json:"full"`  // start from empty gear instead of the base's

	Bonus       map[int]float64 `json:"bonus"` // proto.Stat index -> amount, added to the base's bonus stats
	Race        string          `json:"race"`  // proto.Race name, e.g. RaceUndead
	Talents     string          `json:"talents"`
	Consumables json.RawMessage `json:"consumables"` // ConsumesSpec protojson; replaces the base's

	Targets  int     `json:"targets"`  // >0: this many copies of the first target
	TLevel   int32   `json:"tlevel"`   // first target's level; >=63 can crush, parry haste off
	TMinDmg  float64 `json:"tmindmg"`  // first target's min base melee damage
	THealth  float64 `json:"thealth"`  // first target's health
	TSchool  string  `json:"tschool"`  // proto.SpellSchool name for every target's melee, e.g. SpellSchoolShadow
	Duration float64 `json:"duration"` // fight length; variation becomes 3 s

	Iterations int32 `json:"iterations"` // with targetErrorPct: the cap
	Seed       int64 `json:"seed"`
	StatsOnly  bool  `json:"statsOnly"`  // ComputeStats only, no sim
	Concurrent bool  `json:"concurrent"` // split iterations over every core (one big final sim)
	PrintGear  bool  `json:"printGear"`  // return the equipped gear as .gear.siml text
	Actions    bool  `json:"actions"`    // return every ability's casts, damage and threat
	CastLog    bool  `json:"castLog"`    // sim one more fight at the job's seed and return the sim's log of it

	// Above 0: a Target ± run (SimOptions.precision), in blocks until targetMetric's 95 % ± is at most this percent
	// of its mean, or to the iterations cap.
	TargetErrorPct float64 `json:"targetErrorPct"`
	TargetMetric   string  `json:"targetMetric"` // proto.PrecisionMetric name, e.g. PrecisionMetricTps
}

type Out struct {
	Name                          string
	Dps, Tps, Dtps, Tmi, Cod, Hps float64
	DpsSd, TpsSd, DtpsSd, TmiSd   float64
	Iterations                    int32   // the iterations the sim ran
	ErrorPct                      float64 `json:",omitempty"` // a Target ± run's 95 % ± of its metric, percent of the mean
	Err                           string
	Final, Gear                   []float64
	Sets                          []string
	Items                         []Item `json:",omitempty"` // the gear simmed, one entry per filled slot
	Siml                          string `json:",omitempty"`

	Actions []Action `json:",omitempty"`
	Seconds float64  `json:",omitempty"` // with Actions: the mean fight length
	Log     string   `json:",omitempty"`
}

// Action is one ability of the player or a pet: what it did in a fight, on average over the iterations.
type Action struct {
	Spell   int32  `json:",omitempty"`
	Item    int32  `json:",omitempty"`
	Other   int32  `json:",omitempty"` // proto.OtherAction, such as a white hit
	Tag     int32  `json:",omitempty"` // tells versions of one ability apart
	Pet     string `json:",omitempty"`
	Passive bool   `json:",omitempty"` // a proc: another action set it off
	Pressed bool   `json:",omitempty"` // the rotation cast it itself in one of pressFights fights
	Casts   float64
	Damage  float64
	Threat  float64
}

// The sim counts the casts of an ability's own effects and of many procs like any other, and only its log tells them
// from what the rotation cast. This many more fights are logged for that.
const pressFights = 20

var (
	names     *siml.Names
	bases     = map[string]*proto.RaidSimRequest{}
	basesMu   sync.Mutex
	gearKind  siml.Kind
	defaultFn string
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "preset" {
		if len(os.Args) < 3 {
			fail("usage: bisrun preset <defaults.siml> [<build.siml | .build.json | .gear.json | .apl.json> ...]")
		}
		preset(os.Args[2], os.Args[3:]...)
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "tables" {
		tables(os.Args[2:])
		return
	}
	bulkMode := len(os.Args) > 1 && os.Args[1] == "bulk"
	weightsMode := len(os.Args) > 1 && os.Args[1] == "weights"
	if bulkMode || weightsMode {
		os.Args = append(os.Args[:1], os.Args[2:]...)
	}
	base := flag.String("base", "", "RaidSimRequest protojson used by jobs that name no base")
	workers := flag.Int("workers", runtime.NumCPU(), "parallel jobs; in bulk mode, the goroutines the lanes' blocks run on")
	flag.Parse()
	defaultFn = *base

	sim.RegisterAll()
	var err error
	if names, err = siml.DefaultNames(); err != nil {
		fail("siml names: " + err.Error() + " (build with -tags=with_db)")
	}
	if gearKind, err = siml.KindOf("x.gear.siml"); err != nil {
		fail(err.Error())
	}
	if defaultFn != "" {
		if _, err := loadBase(defaultFn); err != nil {
			fail(err.Error())
		}
	}
	if bulkMode {
		bulkMain(max(1, *workers))
		return
	}
	if weightsMode {
		weightsMain()
		return
	}

	jobs := make(chan Job)
	outs := make(chan Out)
	var wg sync.WaitGroup
	for w := 0; w < max(1, *workers); w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := range jobs {
				outs <- run(j)
			}
		}()
	}
	go func() {
		sc := bufio.NewScanner(os.Stdin)
		sc.Buffer(make([]byte, 1<<20), 1<<24)
		line := 0
		for sc.Scan() {
			line++
			if len(sc.Bytes()) == 0 {
				continue
			}
			var j Job
			if err := json.Unmarshal(sc.Bytes(), &j); err != nil {
				outs <- Out{Name: fmt.Sprintf("line%d", line), Err: "bad job JSON: " + err.Error()}
				continue
			}
			jobs <- j
		}
		close(jobs)
		wg.Wait()
		close(outs)
	}()
	enc := json.NewEncoder(os.Stdout)
	for o := range outs {
		enc.Encode(o)
	}
}

func fail(msg string) {
	fmt.Fprintln(os.Stderr, "bisrun:", msg)
	os.Exit(1)
}

func loadBase(path string) (*proto.RaidSimRequest, error) {
	if path == "" {
		path = defaultFn
	}
	if path == "" {
		return nil, errors.New("job names no base and no -base was given")
	}
	basesMu.Lock()
	defer basesMu.Unlock()
	if b, ok := bases[path]; ok {
		return b, nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	req := &proto.RaidSimRequest{}
	// Strict: a field the sim renamed or retyped since the base was made fails here instead of being dropped.
	if err := protojson.Unmarshal(data, req); err != nil {
		return nil, fmt.Errorf("%s does not match this sim's protos (regenerate it with scryer sim preset): %w", path, err)
	}
	if req.SimOptions == nil || req.Raid == nil || req.Encounter == nil || len(req.Encounter.Targets) == 0 {
		return nil, fmt.Errorf("%s: a base RaidSimRequest needs raid, encounter with a target, and simOptions", path)
	}
	bases[path] = req
	return req, nil
}

func parseGear(text string) (*proto.EquipmentSpec, error) {
	f, err := siml.Parse("x.gear.siml", []byte(text), names, nil)
	if err != nil {
		return nil, fmt.Errorf("gear: %w", err)
	}
	return f.Equipment(), nil
}

func run(j Job) (o Out) {
	o.Name = j.Name
	defer func() {
		if r := recover(); r != nil {
			o.Err = fmt.Sprint(r)
		}
	}()
	req, err := build(j, &o)
	if err != nil {
		o.Err = err.Error()
		return
	}
	if j.StatsOnly {
		return
	}
	plain := googleProto.Clone(req).(*proto.RaidSimRequest)
	var res *proto.RaidSimResult
	if j.Concurrent {
		res = core.RunRaidSimConcurrent(req)
	} else {
		res = core.RunRaidSim(req)
	}
	if res.Error != nil {
		o.Err = res.Error.Message
		return
	}
	m := res.RaidMetrics.Parties[0].Players[0]
	o.Dps, o.DpsSd = m.Dps.Avg, m.Dps.Stdev
	o.Tps, o.TpsSd = m.Threat.Avg, m.Threat.Stdev
	o.Dtps, o.DtpsSd = m.Dtps.Avg, m.Dtps.Stdev
	o.Tmi, o.TmiSd = m.Tmi.Avg, m.Tmi.Stdev
	o.Hps = m.Hps.Avg
	o.Cod = m.ChanceOfDeath
	o.Iterations = req.SimOptions.Iterations
	if res.IterationsDone > 0 {
		o.Iterations = res.IterationsDone
	}
	o.ErrorPct = res.ErrorPct
	if j.Actions {
		o.Seconds = res.AvgIterationDuration
		o.Actions = actions(m, "", float64(o.Iterations))
		log, err := fightLog(plain, pressFights)
		if err != nil {
			o.Err = err.Error()
			return
		}
		o.Actions = markPressed(o.Actions, pressedIn(log))
	}
	if j.CastLog {
		if o.Log, err = fightLog(plain, 1); err != nil {
			o.Err = err.Error()
		}
	}
	return
}

// fightLog returns the sim's log of this many fights of a request, from its seed on.
func fightLog(req *proto.RaidSimRequest, fights int32) (string, error) {
	req = googleProto.Clone(req).(*proto.RaidSimRequest)
	req.SimOptions.Iterations, req.SimOptions.Precision = fights, nil
	req.SimOptions.Debug, req.SimOptions.DebugFirstIteration = fights > 1, true
	res := core.RunRaidSim(req)
	if res.Error != nil {
		return "", errors.New("cast log: " + res.Error.Message)
	}
	return res.Logs, nil
}

type actionKey struct{ spell, item, other, tag int32 }

// A cast of the player's (a pet's label goes on after the number) by an entry of the rotation, in the sim's log.
var rotationCast = regexp.MustCompile(`\(#1\)\] Casting \{(Spell|Item|Other)ID: (\d+)(?:, Tag: (-?\d+))?\}.* APL: `)

// markPressed marks the abilities the rotation cast, and adds those the sim keeps no metrics of, such as a paladin's
// Judgement, whose casts are the logged fights' average.
func markPressed(done []Action, pressed map[actionKey]int) []Action {
	for i, a := range done {
		k := actionKey{a.Spell, a.Item, a.Other, a.Tag}
		if a.Pet == "" && pressed[k] > 0 {
			done[i].Pressed = true
			delete(pressed, k)
		}
	}
	kept := len(done)
	for k, n := range pressed {
		// Queued for the next swing: the press has tag 1, and the swing without one is the cast.
		if k.tag == 1 && slices.ContainsFunc(done[:kept], func(a Action) bool {
			return a.Pressed && a.Tag == 0 && a.Spell == k.spell && a.Item == k.item && a.Other == k.other
		}) {
			continue
		}
		done = append(done, Action{Spell: k.spell, Item: k.item, Other: k.other, Tag: k.tag, Pressed: true,
			Casts: float64(n) / pressFights})
	}
	return done
}

// pressedIn returns the abilities the rotation itself cast in a log, and how often.
func pressedIn(log string) map[actionKey]int {
	out := map[actionKey]int{}
	for _, m := range rotationCast.FindAllStringSubmatch(log, -1) {
		id, _ := strconv.Atoi(m[2])
		tag, _ := strconv.Atoi(m[3]) // none: 0
		k := actionKey{tag: int32(tag)}
		switch m[1] {
		case "Spell":
			k.spell = int32(id)
		case "Item":
			k.item = int32(id)
		default:
			k.other = int32(id)
		}
		out[k]++
	}
	return out
}

// actions returns what each ability of a unit and its pets did in a fight, on average; abilities that did nothing are
// left out.
func actions(u *proto.UnitMetrics, pet string, iterations float64) (out []Action) {
	for _, a := range u.Actions {
		x := Action{Spell: a.Id.GetSpellId(), Item: a.Id.GetItemId(), Other: int32(a.Id.GetOtherId()), Tag: a.Id.Tag,
			Pet: pet, Passive: a.IsPassive}
		for _, t := range a.Targets {
			x.Casts += float64(t.Casts) / iterations
			x.Damage += t.Damage / iterations
			x.Threat += t.Threat / iterations
		}
		if x.Casts != 0 || x.Damage != 0 || x.Threat != 0 {
			out = append(out, x)
		}
	}
	for _, p := range u.Pets {
		out = append(out, actions(p, p.Name, iterations)...)
	}
	return out
}

// build returns the job's request: the base request with the job's gear, player and encounter overrides applied. It
// fills o's Items, Siml (printGear) and the ComputeStats fields Final, Gear and Sets.
func build(j Job, o *Out) (*proto.RaidSimRequest, error) {
	base, err := loadBase(j.Base)
	if err != nil {
		return nil, err
	}
	req := googleProto.Clone(base).(*proto.RaidSimRequest)
	p := req.Raid.Parties[0].Players[0]
	if p.Equipment == nil {
		p.Equipment = &proto.EquipmentSpec{}
	}
	if j.Full {
		p.Equipment.Items = nil
	}
	if j.Gear != "" {
		eq, err := parseGear(j.Gear)
		if err != nil {
			return nil, err
		}
		p.Equipment = googleProto.Clone(eq).(*proto.EquipmentSpec)
	}
	for len(p.Equipment.Items) < numSlots {
		p.Equipment.Items = append(p.Equipment.Items, &proto.ItemSpec{})
	}
	for i, it := range p.Equipment.Items {
		if it == nil {
			p.Equipment.Items[i] = &proto.ItemSpec{}
		}
	}
	for _, it := range j.Items {
		if it.Slot < 0 || it.Slot >= numSlots {
			return nil, fmt.Errorf("slot %d out of range", it.Slot)
		}
		p.Equipment.Items[it.Slot] = &proto.ItemSpec{Id: it.ID, Enchant: it.Enchant, RandomSuffix: it.Suffix}
	}
	if j.Race != "" {
		r, ok := proto.Race_value[j.Race]
		if !ok {
			return nil, errors.New("unknown race " + j.Race)
		}
		p.Race = proto.Race(r)
	}
	if j.Talents != "" {
		p.TalentsString = j.Talents
	}
	if len(j.Consumables) > 0 {
		c := &proto.ConsumesSpec{}
		if err := protojson.Unmarshal(j.Consumables, c); err != nil {
			return nil, errors.New("consumables: " + err.Error())
		}
		p.Consumables = c
	}
	fitStones(p)
	if len(j.Bonus) > 0 {
		st := make([]float64, len(proto.Stat_name))
		if p.BonusStats != nil {
			copy(st, p.BonusStats.Stats)
		}
		for k, v := range j.Bonus {
			if k < 0 || k >= len(st) {
				return nil, fmt.Errorf("bonus stat %d out of range", k)
			}
			st[k] += v
		}
		if p.BonusStats == nil {
			p.BonusStats = &proto.UnitStats{}
		}
		p.BonusStats.Stats = st
	}
	if err := applyEncounter(req.Encounter, j); err != nil {
		return nil, err
	}
	if j.Iterations > 0 {
		req.SimOptions.Iterations = j.Iterations
	}
	if j.Seed != 0 {
		req.SimOptions.RandomSeed = j.Seed
	}
	if j.TargetErrorPct > 0 {
		m, err := precisionMetric(j.TargetMetric)
		if err != nil {
			return nil, err
		}
		req.SimOptions.Precision = &proto.SimPrecision{TargetErrorPct: j.TargetErrorPct, Metric: m}
	}

	for s, it := range p.Equipment.Items {
		if it.Id != 0 {
			o.Items = append(o.Items, Item{Slot: s, ID: it.Id, Enchant: it.Enchant, Suffix: it.RandomSuffix})
		}
	}
	if j.PrintGear {
		o.Siml = string(siml.Print(gearKind, core.PlayerProtoToSpec(p),
			&proto.IndividualSimSettings{Player: &proto.Player{Equipment: p.Equipment}}, nil, names))
	}

	cs := core.ComputeStats(&proto.ComputeStatsRequest{Raid: req.Raid, Encounter: req.Encounter, SkipRotation: true})
	if cs.ErrorResult != "" {
		return nil, errors.New(cs.ErrorResult)
	}
	ps := cs.RaidStats.Parties[0].Players[0]
	o.Final, o.Gear, o.Sets = ps.FinalStats.Stats, ps.GearStats.Stats, ps.Sets
	return req, nil
}

// fitStones swaps the Dense sharpening stone and weightstone to the one each hand's weapon takes, none when neither
// fits, as upstream's Batch lanes do (sim/core/bulk/weapons.go adjustCandidateImbues, unexported). The sim drops a
// stone its weapon does not take, so without this a staff or mace would sim with no stone. Other imbues stay.
func fitStones(p *proto.Player) {
	c := p.GetConsumables()
	if c == nil {
		return
	}
	c.MhImbueId = stoneFor(c.MhImbueId, p.Equipment.Items[proto.ItemSlot_ItemSlotMainHand])
	c.OhImbueId = stoneFor(c.OhImbueId, p.Equipment.Items[proto.ItemSlot_ItemSlotOffHand])
}

func stoneFor(imbue int32, weapon *proto.ItemSpec) int32 {
	if imbue != core.DenseSharpeningStoneID && imbue != core.DenseWeightstoneID {
		return imbue
	}
	item := core.GetItemByID(weapon.GetId())
	switch {
	case item == nil:
		return 0
	case slices.Contains(core.SharpWeaponTypes, item.WeaponType):
		return core.DenseSharpeningStoneID
	case slices.Contains(core.BluntWeaponTypes, item.WeaponType):
		return core.DenseWeightstoneID
	}
	return 0
}

func precisionMetric(name string) (proto.PrecisionMetric, error) {
	if name == "" {
		return proto.PrecisionMetric_PrecisionMetricDps, nil
	}
	v, ok := proto.PrecisionMetric_value[name]
	if !ok {
		return 0, errors.New("unknown precision metric " + name)
	}
	return proto.PrecisionMetric(v), nil
}

func applyEncounter(enc *proto.Encounter, j Job) error {
	t0 := enc.Targets[0]
	if j.TLevel > 0 {
		t0.Level = j.TLevel
		t0.CanCrush = j.TLevel >= 63
		t0.ParryHaste = false
	}
	if j.TMinDmg > 0 {
		t0.MinBaseDamage = j.TMinDmg
	}
	if j.THealth > 0 {
		for len(t0.Stats) <= int(proto.Stat_StatHealth) {
			t0.Stats = append(t0.Stats, 0)
		}
		t0.Stats[proto.Stat_StatHealth] = j.THealth
	}
	if j.Targets > 0 {
		ts := []*proto.Target{t0}
		for i := 1; i < j.Targets; i++ {
			t := googleProto.Clone(t0).(*proto.Target)
			t.Id = t0.Id + int32(i)
			t.Name = fmt.Sprintf("%s %d", t0.Name, i+1)
			ts = append(ts, t)
		}
		enc.Targets = ts
	}
	if j.TSchool != "" {
		v, ok := proto.SpellSchool_value[j.TSchool]
		if !ok {
			return errors.New("unknown spell school " + j.TSchool)
		}
		for _, t := range enc.Targets {
			t.SpellSchool = proto.SpellSchool(v)
		}
	}
	if j.Duration > 0 {
		enc.Duration = j.Duration
		enc.DurationVariation = 3
	}
	return nil
}

// preset prints the RaidSimRequest the site's individual sim sends for a full .siml setup: the player alone in the
// first of five parties with its buffs and debuffs, against the setup's encounter. A ring enchant needs Enchanting,
// so a player without it is simmed without ring enchants, as upstream does.
// The encounter the site gives a setup whose encounter names no target (ui/sim/raid/encounter.ts
// defaultEncounterProto): the sim's preset Default/Raid Target tuned for its content, as the site's raidTargetProto
// is generated, with BlockValue 54; a 180 s fight with 5 s variation and the execute phases at 20 % and 35 %; Hyjal
// Summit with its area types. What the setup's own encounter section sets wins.
func siteDefaultEncounter(own *proto.Encounter) *proto.Encounter {
	pt := core.GetPresetTargetWithPath("Default/Raid Target")
	if pt == nil {
		fail("the sim registers no preset target Default/Raid Target, so a setup without an encounter target has no default fight")
	}
	target := pt.TunedConfig()
	for len(target.Stats) <= int(proto.Stat_StatBlockValue) {
		target.Stats = append(target.Stats, 0)
	}
	target.Stats[proto.Stat_StatBlockValue] = 54
	enc := &proto.Encounter{
		Duration:             180,
		DurationVariation:    5,
		ExecuteProportion_20: 0.2,
		ExecuteProportion_35: 0.35,
		ZoneId:               16597, // Hyjal Summit
		AreaTypes:            []proto.AreaType{proto.AreaType_AreaTypeForestGrassland, proto.AreaType_AreaTypeMountainous},
	}
	if own != nil {
		if len(own.AreaTypes) > 0 {
			enc.AreaTypes = nil // Merge appends a repeated field; the setup's own list replaces Hyjal's.
		}
		googleProto.Merge(enc, own)
	}
	enc.Targets = []*proto.Target{target}
	return enc
}

type WeaponCap struct {
	Type    int32 `json:"type"` // proto.WeaponType
	TwoHand bool  `json:"twoHand"`
}

type ClassCaps struct {
	Name    string      `json:"name"`    // proto.Class name
	Armor   []int32     `json:"armor"`   // proto.ArmorType, heaviest first
	Weapons []WeaponCap `json:"weapons"` // proto.WeaponType the class can use, and whether two-handed
	Ranged  []int32     `json:"ranged"`  // proto.RangedWeaponType
	Races   []string    `json:"races"`   // proto.Race names
}

type PresetPlayer struct {
	Class     int32  `json:"class"`
	ClassName string `json:"className"`
	Spec      string `json:"spec"` // proto.Spec name
	DualWield bool   `json:"dualWield"`
	Race      string `json:"race"`
}

// tables prints ClassArmorTypeCapabilities, ClassWeaponTypeCapabilities, ClassRangedWeaponTypeCapabilities,
// ClassRaceCapabilities and SpecCanDualWieldCapabilities keyed by class id, every proto.Race name, and for each
// preset path its first player's class, spec, dual-wield capability and race.
func tables(presets []string) {
	sim.RegisterAll()
	out := struct {
		Classes   map[int32]ClassCaps     `json:"classes"`
		DualWield []string                `json:"dualWield"`
		Races     []string                `json:"races"`
		Presets   map[string]PresetPlayer `json:"presets"`
	}{Classes: map[int32]ClassCaps{}, Presets: map[string]PresetPlayer{}}
	for class, armor := range core.ClassArmorTypeCapabilities {
		c := ClassCaps{Name: class.String(), Armor: []int32{}, Weapons: []WeaponCap{}, Ranged: []int32{}, Races: []string{}}
		for _, a := range armor {
			c.Armor = append(c.Armor, int32(a))
		}
		for wt, e := range core.ClassWeaponTypeCapabilities[class] {
			c.Weapons = append(c.Weapons, WeaponCap{Type: int32(wt), TwoHand: e.CanUseTwoHand})
		}
		slices.SortFunc(c.Weapons, func(a, b WeaponCap) int { return int(a.Type - b.Type) })
		for _, r := range core.ClassRangedWeaponTypeCapabilities[class] {
			c.Ranged = append(c.Ranged, int32(r))
		}
		for _, r := range core.ClassRaceCapabilities[class] {
			c.Races = append(c.Races, r.String())
		}
		out.Classes[int32(class)] = c
	}
	for spec, ok := range core.SpecCanDualWieldCapabilities {
		if ok {
			out.DualWield = append(out.DualWield, spec.String())
		}
	}
	slices.Sort(out.DualWield)
	for v := range proto.Race_name {
		if v != 0 {
			out.Races = append(out.Races, proto.Race(v).String())
		}
	}
	slices.Sort(out.Races)
	for _, path := range presets {
		req, err := loadBase(path)
		if err != nil {
			fail(err.Error())
		}
		p := req.Raid.Parties[0].Players[0]
		spec, err := core.PlayerProtoToSpecSafe(p)
		if err != nil {
			fail(path + ": " + err.Error())
		}
		out.Presets[path] = PresetPlayer{Class: int32(p.Class), ClassName: p.Class.String(), Spec: spec.String(),
			DualWield: core.SpecCanDualWieldCapabilities[spec], Race: p.Race.String()}
	}
	b, err := json.MarshalIndent(out, "", " ")
	if err != nil {
		fail(err.Error())
	}
	fmt.Println(string(b))
}

// A setup or build file: .siml, or the site's settings JSON (.json), read as the site reads it, unknown fields ignored.
func readSetup(path string) *proto.IndividualSimSettings {
	if isJSON(path) {
		data, err := os.ReadFile(path)
		if err != nil {
			fail(err.Error())
		}
		s := &proto.IndividualSimSettings{}
		if err := (protojson.UnmarshalOptions{DiscardUnknown: true}).Unmarshal(data, s); err != nil {
			fail(path + ": " + err.Error())
		}
		if s.GetPlayer() == nil {
			fail(path + " holds no player")
		}
		return s
	}
	f, err := siml.ReadFile(path)
	if err != nil {
		fail(err.Error())
	}
	if f.Settings.GetPlayer() == nil {
		fail(path + " holds no player")
	}
	return f.Settings
}

// layBuild puts a build over a setup as the site does when a build is loaded (ui/app/preset_utils.ts
// makePresetSettingsHelper, ui/features/settings/model/apply_build.ts applyBuild): what the build states replaces the
// setup's, whole message by whole message. The spec options are one message, so an option the build leaves out goes
// back to its zero value instead of keeping the setup's. In front of the target or behind stays the setup's for a
// .siml build, which the site drops it from, and comes from a JSON build.
func layBuild(s, build *proto.IndividualSimSettings, fromJSON bool) error {
	p, b := s.Player, build.Player
	from, err := core.PlayerProtoToSpecSafe(b)
	if err != nil {
		return err
	}
	if to, err := core.PlayerProtoToSpecSafe(p); err != nil {
		return err
	} else if to != from {
		return fmt.Errorf("the build is for %s, the setup for %s", from, to)
	}
	if build.Encounter != nil {
		return errors.New("the build states an encounter, which preset does not lay over a setup")
	}
	if b.Equipment != nil {
		p.Equipment = b.Equipment
	}
	p.EnableItemSwap, p.ItemSwap = b.EnableItemSwap, b.ItemSwap
	if b.TalentsString != "" {
		p.TalentsString = b.TalentsString
	}
	if b.Rotation != nil {
		p.Rotation = b.Rotation
	}
	if b.Consumables != nil {
		p.Consumables = b.Consumables
	}
	if b.Buffs != nil {
		p.Buffs = b.Buffs
	}
	if b.Race != proto.Race_RaceUnknown {
		p.Race = b.Race
	}
	if b.Profession1 != proto.Profession_ProfessionUnknown {
		p.Profession1 = b.Profession1
	}
	if b.Profession2 != proto.Profession_ProfessionUnknown {
		p.Profession2 = b.Profession2
	}
	p.Spec = b.Spec
	p.DistanceFromTarget = b.DistanceFromTarget
	if fromJSON {
		p.InFrontOfTarget = b.InFrontOfTarget
	}
	if b.ReactionTimeMs != 0 {
		p.ReactionTimeMs, p.ReactionTimeMaxMs = b.ReactionTimeMs, b.ReactionTimeMaxMs
	}
	if b.ChannelClipDelayMs != 0 || b.ChannelClipDelayMaxMs != 0 {
		p.ChannelClipDelayMs, p.ChannelClipDelayMaxMs = b.ChannelClipDelayMs, b.ChannelClipDelayMaxMs
	}
	if build.RaidBuffs != nil {
		s.RaidBuffs = build.RaidBuffs
	}
	if build.PartyBuffs != nil {
		s.PartyBuffs = build.PartyBuffs
	}
	if build.Debuffs != nil {
		s.Debuffs = build.Debuffs
	}
	return nil
}

// layPart puts one of the site's preset gear or rotation files over a setup: its JSON is the EquipmentSpec or
// APLRotation message itself. Reports whether path names such a file. Read strictly: a field this sim does not know
// fails instead of being dropped.
func layPart(s *proto.IndividualSimSettings, path string) (bool, error) {
	var part googleProto.Message
	switch name := strings.ToLower(path); {
	case strings.HasSuffix(name, ".gear.json"):
		s.Player.Equipment = &proto.EquipmentSpec{}
		part = s.Player.Equipment
	case strings.HasSuffix(name, ".apl.json"):
		s.Player.Rotation = &proto.APLRotation{}
		part = s.Player.Rotation
	default:
		return false, nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return true, err
	}
	return true, protojson.Unmarshal(data, part)
}

func isJSON(path string) bool { return strings.HasSuffix(strings.ToLower(path), ".json") }

func preset(path string, builds ...string) {
	sim.RegisterAll()
	s := readSetup(path)
	for _, b := range builds {
		if ok, err := layPart(s, b); err != nil {
			fail(b + ": " + err.Error())
		} else if ok {
			continue
		}
		if err := layBuild(s, readSetup(b), isJSON(b)); err != nil {
			fail(b + ": " + err.Error())
		}
	}
	player := googleProto.Clone(s.GetPlayer()).(*proto.Player)
	if player.Rotation == nil || player.Rotation.Type != proto.APLRotation_TypeAPL {
		fmt.Fprintln(os.Stderr, "bisrun: warning: the setup's rotation is not an APL; the sim runs APL rows only")
	}
	if player.Profession1 != proto.Profession_Enchanting && player.Profession2 != proto.Profession_Enchanting {
		for _, slot := range []proto.ItemSlot{proto.ItemSlot_ItemSlotFinger1, proto.ItemSlot_ItemSlotFinger2} {
			if items := player.GetEquipment().GetItems(); int(slot) < len(items) && items[slot] != nil {
				items[slot].Enchant = 0
			}
		}
	}
	pb, rb, db := s.PartyBuffs, s.RaidBuffs, s.Debuffs
	if pb == nil {
		pb = &proto.PartyBuffs{}
	}
	if rb == nil {
		rb = &proto.RaidBuffs{}
	}
	if db == nil {
		db = &proto.Debuffs{}
	}
	raid := core.SinglePlayerRaidProto(player, pb, rb, db)
	for len(raid.Parties) < 5 {
		raid.Parties = append(raid.Parties, &proto.Party{})
	}
	raid.Tanks = s.Tanks
	raid.TargetDummies = s.TargetDummies
	if s.Encounter == nil || len(s.Encounter.Targets) == 0 {
		s.Encounter = siteDefaultEncounter(s.Encounter)
	}
	opts := &proto.SimOptions{Iterations: s.GetSettings().GetIterations(), RandomSeed: s.GetSettings().GetFixedRngSeed()}
	if opts.Iterations == 0 {
		opts.Iterations = 12500
	}
	if opts.RandomSeed == 0 {
		opts.RandomSeed = 1
	}
	req := &proto.RaidSimRequest{Raid: raid, Encounter: s.Encounter, SimOptions: opts, Type: proto.SimType_SimTypeIndividual}
	b, err := protojson.MarshalOptions{Indent: " "}.Marshal(req)
	if err != nil {
		fail(err.Error())
	}
	fmt.Println(string(b))
}

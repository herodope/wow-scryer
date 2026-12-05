module scryer/bisrun

go 1.27.0

require (
	github.com/wowsims/forever v0.0.0
	google.golang.org/protobuf v1.36.12
)

// `scryer sim build` compiles a copy of this folder at data_root/sim/build/bisrun,
// where this path is the pinned sim checkout (data_root/sim/vendor/forever),
// never patched.
replace github.com/wowsims/forever => ../../vendor/forever

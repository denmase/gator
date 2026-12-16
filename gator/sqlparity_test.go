package gator_test

import (
	"encoding/json"
	"fmt"
	"math"
	"math/big"
	"os"
	"sort"
	"testing"

	"aggregator/gator"
)

// TestSQLParity runs every case in testdata/sqlparity/cases.json and compares
// the engine result with the equivalent SQL query (computed by gen.py on a
// customer -> loan -> payment model in SQLite, exported as nested JSON in
// data.json). Regenerate the fixtures with `python3 gen.py`.
//
// A case with known_divergence documents a deliberate difference from SQL; it
// must still differ, otherwise the marker is stale and the test fails.
func TestSQLParity(t *testing.T) {
	var data []interface{}
	readJSON(t, "testdata/sqlparity/data.json", &data)
	var file struct {
		Cases []struct {
			Name       string                   `json:"name"`
			DSL        gator.AggregateRequest   `json:"-"`
			RawDSL     json.RawMessage          `json:"dsl"`
			GroupCols  []string                 `json:"group_cols"`
			Expected   []map[string]interface{} `json:"expected"`
			Divergence string                   `json:"known_divergence"`
		} `json:"cases"`
	}
	readJSON(t, "testdata/sqlparity/cases.json", &file)
	if len(file.Cases) == 0 {
		t.Fatal("no SQL parity cases")
	}
	for _, tc := range file.Cases {
		tc := tc
		t.Run(tc.Name, func(t *testing.T) {
			var req gator.AggregateRequest
			if err := json.Unmarshal(tc.RawDSL, &req); err != nil {
				t.Fatal(err)
			}
			store := gator.NewStore()
			store.Register("data", data)
			req.Dataset = "data"
			rows, err := gator.Aggregate(store, req)
			var diffs []string
			if err != nil {
				diffs = append(diffs, "engine error: "+err.Error())
			} else {
				diffs = compareRows(tc.GroupCols, tc.Expected, rows, req)
			}
			switch {
			case tc.Divergence != "" && len(diffs) == 0:
				t.Errorf("known divergence no longer differs from SQL, remove the marker: %s", tc.Divergence)
			case tc.Divergence != "":
				t.Logf("KNOWN DIVERGENCE (%s): %d difference(s), first: %s", tc.Divergence, len(diffs), diffs[0])
			case len(diffs) > 0:
				if len(diffs) > 8 {
					diffs = diffs[:8]
				}
				t.Errorf("differs from SQL:\n  %v", diffs)
			}
		})
	}
}

func readJSON(t *testing.T, path string, v interface{}) {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, v); err != nil {
		t.Fatal(err)
	}
}

func keyOf(cols []string, get func(string) interface{}) string {
	parts := make([]interface{}, len(cols))
	for i, c := range cols {
		parts[i] = get(c)
	}
	b, _ := json.Marshal(parts)
	return string(b)
}

func compareRows(groupCols []string, expected []map[string]interface{}, rows []interface{}, req gator.AggregateRequest) []string {
	var diffs []string
	got := map[string]map[string]interface{}{}
	for _, r := range rows {
		v := gator.RowValues(r)
		got[keyOf(groupCols, func(c string) interface{} { return v[c] })] = v
	}
	seen := map[string]bool{}
	for _, e := range expected {
		k := keyOf(groupCols, func(c string) interface{} { return e[c] })
		seen[k] = true
		g, ok := got[k]
		if !ok {
			diffs = append(diffs, fmt.Sprintf("group %s missing in gator output", k))
			continue
		}
		for _, a := range req.Aggregations {
			alias := a.Alias
			want, gv := e[alias], g[alias]
			if want == nil {
				if gv != nil {
					diffs = append(diffs, fmt.Sprintf("group %s %s: SQL NULL, gator %v", k, alias, gv))
				}
				continue
			}
			if gv == nil {
				diffs = append(diffs, fmt.Sprintf("group %s %s: SQL %v, gator NULL", k, alias, want))
				continue
			}
			wr, _ := new(big.Rat).SetString(fmt.Sprint(want))
			wf, _ := wr.Float64()
			gf, ok := gator.ToFloat64(gv)
			if !ok || math.Abs(wf-gf) > 1e-6*math.Max(1, math.Abs(wf)) {
				diffs = append(diffs, fmt.Sprintf("group %s %s: SQL %v, gator %v", k, alias, wf, gv))
			}
		}
	}
	var extra []string
	for k := range got {
		if !seen[k] {
			extra = append(extra, k)
		}
	}
	sort.Strings(extra)
	for _, k := range extra {
		diffs = append(diffs, "group "+k+" present in gator output but not in SQL")
	}
	return diffs
}

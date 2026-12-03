package main

import "testing"

func TestParseIDs(t *testing.T) {
	cases := []struct {
		in   string
		want []uint32
	}{
		{"1", []uint32{1}},
		{"1,2,3", []uint32{1, 2, 3}},
		{" 0x06a9613b ", []uint32{0x06a9613b}},
		{"0x0add4d4e,7", []uint32{0x0add4d4e, 7}},
		{"4294967295", []uint32{4294967295}},
	}
	for _, c := range cases {
		got, err := parseIDs(c.in)
		if err != nil {
			t.Fatalf("%q: %v", c.in, err)
		}
		if len(got) != len(c.want) {
			t.Fatalf("%q = %v", c.in, got)
		}
		for i := range c.want {
			if got[i] != c.want[i] {
				t.Fatalf("%q = %v, want %v", c.in, got, c.want)
			}
		}
	}
}

func TestParseIDsRejects(t *testing.T) {
	for _, in := range []string{"", "  ", ",", "abc", "0xzz", "-1", "4294967296", "1,,x"} {
		if got, err := parseIDs(in); err == nil {
			t.Errorf("%q accepted as %v", in, got)
		}
	}
}

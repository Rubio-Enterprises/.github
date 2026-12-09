# standards test-gate output

What `standards test-gate --manifest .proof/7.json` printed (`output.txt`) and wrote to
`reports/test-gate.json` (`test-gate.json`) in a repository whose `bin/test.sh` passes, whose
`bin/typecheck.sh` exits 2, whose `package` concern is opted out, and whose manifest names a test
the reports do not hold. It was run from
[standards#1127 feat: add standards test-gate, the one gate command](https://github.com/Rubio-Enterprises/standards/pull/1127)
at `9747c87`. `tests/test_gate_annotate.py` checks the annotator against it.

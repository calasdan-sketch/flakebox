
# Flakebox report (DB)

## Flaky (pass AND fail - quarantine candidates)
| test | flake rate | fails/passes | runs | proof | top failure |
|---|---|---|---|---|---|
| `tests.a.TestA::test_scatter` | 27% (14-44%) | 8/22 | 30 | - | [timing] timeout after Ns |
| `` tests.a.TestA::test_evil\|`\x1b[2J\u202e `` | 20% (10-37%) | 6/24 | 30 | - | ::error::pwned %0A |

_Cost, newest 30 run(s): 30 ended red; 0 of those had no failing test except ones listed as flaky or quarantined._

## Regressed (was passing, failing since - a break, not a flake: fix it, don't quarantine)
- `tests.a.TestA::test_step` - failing in the last 8 run(s) after 22 mostly-passing; last good commit c21, first bad c22: bisect between them; AssertionError: assert 500 == 200
  run: `git bisect start c22 c21 --`

## Consistently failing (broken, not flaky - fix, don't quarantine)
- `tests.a.TestA::test_dead` (30 failures, 0 passes; ImportError: no module named x)


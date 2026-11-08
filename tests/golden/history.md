
tests.a.TestA::test_step: regressed - 22 passed, 8 failed over 30 executed runs (0 skipped)

  8 failure(s) in 30 runs: the rate is 27% (14-44%) (95% interval)
  REGRESSION, not a flake: - failing in the last 8 run(s) after 22 mostly-passing; last good commit c21, first bad c22: bisect between them; AssertionError: assert 500 == 200
  failure modes (numbers shown as N):
      8x AssertionError: assert 500 == 200

  failed  c29  AssertionError: assert 500 == 200
  failed  c28  AssertionError: assert 500 == 200
  failed  c27  AssertionError: assert 500 == 200
  failed  c26  AssertionError: assert 500 == 200
  failed  c25  AssertionError: assert 500 == 200
  failed  c24  AssertionError: assert 500 == 200
  failed  c23  AssertionError: assert 500 == 200
  failed  c22  AssertionError: assert 500 == 200
  passed  c21
  passed  c20
  passed  c19
  passed  c18
  passed  c17
  passed  c16
  passed  c15
  passed  c14
  passed  c13
  passed  c12
  passed  c11
  passed  c10

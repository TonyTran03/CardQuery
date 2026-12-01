DELETE FROM drift_runs WHERE run_id LIKE 'seed-%';

INSERT INTO drift_runs
  (run_id, window_start, window_end, drift_detected, drift_share,
   drifted_columns, model_metrics, evidently_report)
SELECT
  'seed-normal-' || g,
  now() - make_interval(mins => g) - interval '1 minute',
  now() - make_interval(mins => g),
  false, 0.0, '[]'::jsonb,
  jsonb_build_object('n_requests', 100, 'n_labeled_successes', 95, 'label_coverage', 0.95,
                     'exact_match', 0.86 + (g % 3) * 0.01, 'micro_f1', 0.92),
  '{}'::jsonb
FROM generate_series(0, 29) AS g;

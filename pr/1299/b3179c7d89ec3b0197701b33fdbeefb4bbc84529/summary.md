| Metric | Value |
|--------|-------|
| Total tests | 4658 |
| Total time | 298.92s |
| Mean | 0.0642s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 10.858 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 9.540 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 8.156 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 5.749 |
| `test.test_ab::test_ab_judges_a_claim_on_a_metric_the_change_adds` | 5.613 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 5.451 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 5.419 |
| `test.test_over_time_save_perf::test_save_faster_without_aggregated_tab` | 5.304 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 5.293 |
| `test.test_ab::test_ab_measures_each_side_with_its_own_code` | 5.191 |

</details>
| Metric | Value |
|--------|-------|
| Total tests | 4300 |
| Total time | 339.26s |
| Mean | 0.0789s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 13.316 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 11.654 |
| `test.test_evidence_flow::test_every_svg_keeps_the_motion_rule` | 6.775 |
| `test.test_over_time_save_perf::test_save_faster_without_aggregated_tab` | 6.725 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 6.522 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 6.483 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 6.436 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 6.382 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 6.329 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 6.238 |

</details>
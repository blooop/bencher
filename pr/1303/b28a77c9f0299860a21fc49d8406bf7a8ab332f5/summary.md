| Metric | Value |
|--------|-------|
| Total tests | 4660 |
| Total time | 385.73s |
| Mean | 0.0828s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 17.212 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 11.291 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 9.435 |
| `test.test_ab::test_ab_judges_a_claim_on_a_metric_the_change_adds` | 6.940 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 6.888 |
| `test.test_evidence_flow::test_every_svg_keeps_the_motion_rule` | 6.849 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 6.846 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 6.844 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 6.545 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 6.428 |

</details>
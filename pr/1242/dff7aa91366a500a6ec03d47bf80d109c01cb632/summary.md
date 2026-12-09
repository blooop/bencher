| Metric | Value |
|--------|-------|
| Total tests | 4186 |
| Total time | 353.25s |
| Mean | 0.0844s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 12.358 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 12.148 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 7.633 |
| `test.test_ab::test_ab_judges_a_claim_on_a_metric_the_change_adds` | 7.498 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 7.371 |
| `test.test_evidence_flow::test_every_svg_keeps_the_motion_rule` | 7.099 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 7.094 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 7.086 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 6.998 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 6.858 |

</details>
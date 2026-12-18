| Metric | Value |
|--------|-------|
| Total tests | 4658 |
| Total time | 369.27s |
| Mean | 0.0793s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 12.899 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 12.248 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 9.246 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 7.552 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 7.514 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 7.368 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 7.233 |
| `test.test_ab::test_ab_explicit_base_and_image_url` | 7.132 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 7.064 |
| `test.test_ab::test_ab_measures_each_side_with_its_own_code` | 6.978 |

</details>
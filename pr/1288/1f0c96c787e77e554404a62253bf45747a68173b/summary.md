| Metric | Value |
|--------|-------|
| Total tests | 4638 |
| Total time | 444.90s |
| Mean | 0.0959s |
| Median | 0.0030s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 16.014 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 12.047 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 10.116 |
| `test.test_ab::test_ab_explicit_base_and_image_url` | 7.910 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 7.536 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 7.501 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 7.451 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 7.209 |
| `test.test_ab::test_ab_judges_a_claim_on_a_metric_the_change_adds` | 7.097 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 7.065 |

</details>
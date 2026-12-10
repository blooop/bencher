| Metric | Value |
|--------|-------|
| Total tests | 4236 |
| Total time | 310.24s |
| Mean | 0.0732s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 11.918 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 11.664 |
| `test.test_ab::test_ab_judges_a_claim_on_a_metric_the_change_adds` | 7.429 |
| `test.test_ab::test_ab_reports_which_side_failed_and_keeps_its_output` | 6.691 |
| `test.test_ab::test_ab_explicit_base_and_image_url` | 6.690 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 6.686 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 6.548 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 6.517 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 6.497 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 6.472 |

</details>
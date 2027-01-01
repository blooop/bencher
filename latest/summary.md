| Metric | Value |
|--------|-------|
| Total tests | 4658 |
| Total time | 441.74s |
| Mean | 0.0948s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 17.042 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 12.820 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 9.373 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 7.604 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 7.561 |
| `test.test_ab::test_ab_runs_an_ignored_interpreter_on_the_base_side_too` | 7.505 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 7.416 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 7.249 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 7.154 |
| `test.test_ab::test_ab_explicit_base_and_image_url` | 7.112 |

</details>
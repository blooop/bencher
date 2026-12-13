| Metric | Value |
|--------|-------|
| Total tests | 4611 |
| Total time | 351.08s |
| Mean | 0.0761s |
| Median | 0.0020s |

<details>
<summary>Top 10 slowest tests</summary>

| Test | Time (s) |
|------|----------|
| `test.test_bench_examples.TestBenchExamples::test_example_meta` | 13.607 |
| `test.test_ab::test_ab_on_a_clean_tree_names_the_head_even_when_its_output_is_not_ignored` | 10.581 |
| `test.test_evidence_flow::test_every_svg_keeps_the_motion_rule` | 6.778 |
| `test.test_ab::test_ab_explicit_base_and_image_url` | 6.557 |
| `test.test_ab::test_ab_without_images_pushes_nothing` | 6.431 |
| `test.test_ab::test_ab_images_pushes_them_to_the_evidence_ref_and_links_them` | 6.418 |
| `test.test_ab::test_ab_images_without_a_github_remote_keeps_text_and_exits_0` | 6.318 |
| `test.test_ab::test_ab_png_dir_writes_one_png_per_metric` | 6.296 |
| `test.test_ab::test_no_show_env_keeps_bn_run_from_serving_the_report` | 6.194 |
| `test.test_svg_seaborn::test_seaborn_style_is_the_same_bytes_in_two_processes` | 6.173 |

</details>
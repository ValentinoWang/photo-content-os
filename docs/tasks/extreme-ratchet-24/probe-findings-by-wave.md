# 探针全量问题清单（线上业务源码，按波次）

## ARCH-12 循环依赖

- [['studio/media_review.py', 'studio/project_store.py', 'studio/work_trash.py']]

## 第1波 REL-21-silent-except-pass（4 处）

- `scripts/direct_video/revisions.py:175` 宽泛捕获异常后直接 pass 静默吞错，掩盖外部依赖故障（违反 BE-11 / #21）
- `scripts/intake/promote_inbox_batch_to_project.py:403` 宽泛捕获异常后直接 pass 静默吞错，掩盖外部依赖故障（违反 BE-11 / #21）
- `scripts/intake/promote_inbox_batch_to_project.py:462` 宽泛捕获异常后直接 pass 静默吞错，掩盖外部依赖故障（违反 BE-11 / #21）
- `scripts/intake/promote_inbox_batch_to_project.py:469` 宽泛捕获异常后直接 pass 静默吞错，掩盖外部依赖故障（违反 BE-11 / #21）

## 第1波 REL-21-unreadable-masquerading-empty（1 处）

- `scripts/media.py:1044` 异常分支直接返回空集合 []/{}，把「读不到/依赖挂掉」伪装成「正常无数据」（违反 BE-11 / #21）

## 第2波 REL-22-jsonl-splitlines（1 处）

- `scripts/media_ops/rollback_media_migration.py:33` 对 JSONL/账本流使用 .splitlines() 会在合法字符串内的 U+2028/\x85 处断行（BE-19 / #22）

## 第2波 REL-22-naive-datetime-now（2 处）

- `scripts/media.py:142` 调用无时区 datetime.now() 在跨时区/夏令时切换下会产生时间漂移或比较崩溃（BE-27 / #22）
- `scripts/tooling/create_demo_project.py:90` 调用无时区 datetime.now() 在跨时区/夏令时切换下会产生时间漂移或比较崩溃（BE-27 / #22）

## 第2波 REL-23-non-atomic-state-write（44 处）

- `evidence/2026-10-12/OA/timeout-in-flight.py:39` 直接调用 evidence / 'timeout-in-flight.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `evidence/2026-10-20/r210-music-link-import/phase2e/compare-request-structure.py:60` 直接调用 Path(__file__).with_name('request-structure-comparison.json').write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `evidence/2026-10-26/R277-shot-visual-revision/capture_api.py:41` 直接调用 output / 'api-examples.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `evidence/2026-10-26/R277-shot-visual-revision/probe_opus.py:24` 直接调用 Path(__file__).with_name('opus-image-probe.json').write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `evidence/2026-10-26/R278-direct-rescript/live_sample.py:32` 直接调用 EVIDENCE / 'live-result.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/bridge/migrate_content_os.py:169` 直接调用 registry_path.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/direct_video/recipe_library.py:197` 直接调用 manifest_path.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/direct_video/recipe_library.py:283` 直接调用 CLIPS_MANIFEST.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/direct_video/recipe_library.py:285` 直接调用 ROOT / 'index.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/direct_video/recipe_library.py:538` 直接调用 ROOT / 'index.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/edit_backends/editors/chatcut_handoff.py:66` 直接调用 output_dir / 'handoff.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/edit_backends/editors/chatcut_handoff.py:123` 直接调用 package / 'tools.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/edit_backends/editors/chatcut_handoff.py:149` 直接调用 package / 'mcp-results.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/edit_backends/editors/chatcut_handoff.py:157` 直接调用 package / 'handoff-result.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/edit_backends/execution.py:22` 直接调用 output / 'editor-failure.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/intake/archive_project.py:180` 直接调用 archive_dir / 'archive_manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/intake/project_bootstrap.py:401` 直接调用 manifest.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/legacy_jianying/rewrite_media_references.py:166` 直接调用 evidence / 'draft-rewrite-plan.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/legacy_jianying/rewrite_media_references.py:184` 直接调用 backup_root / 'manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/legacy_jianying/rewrite_media_references.py:191` 直接调用 evidence / 'draft-rewrite.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/media_ops/migrate_media_layout.py:54` 直接调用 evidence / 'before-files.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/media_ops/migrate_media_layout.py:79` 直接调用 evidence / 'after-files.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/media_ops/migrate_media_layout.py:80` 直接调用 evidence / ('dry-run.json' if not execute else 'migration.json').write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/music_analysis/verify_runtime.py:98` 直接调用 evidence / 'runtime.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/music_analysis/verify_runtime.py:99` 直接调用 evidence / 'api-final.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/capture_nfd_gallery.py:874` 直接调用 out_dir / 'manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/capture_nfd_gallery.py:878` 直接调用 out_dir / 'steps.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/check_r223_design.py:50` 直接调用 evidence / 'design-checks.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/compare_r220_screenshots.py:51` 直接调用 root / 'screenshot-manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/compare_r220_screenshots.py:52` 直接调用 root / 'comparison-manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/compare_r220_screenshots.py:78` 直接调用 root / 'artifact-verification.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/measure_r227_real_audio.py:266` 直接调用 directory / 'measurements.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/qa/r275_screenshot_bundle.py:74` 直接调用 evidence / 'screenshot-manifest.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/tooling/sync_obsidian_docs.py:32` 直接调用 evidence / 'updated-documents.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/video_tools/video_candidate.py:323` 直接调用 output_dir / 'candidate.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/video_tools/video_subtitles.py:212` 直接调用 path.with_suffix('.frames.json').write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `scripts/video_tools/video_subtitles.py:289` 直接调用 output.with_suffix('.subtitle-style.json').write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:298` 直接调用 assets / 'session.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:499` 直接调用 ctx['run'] / 'native-editor.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:519` 直接调用 ctx['run'] / 'studio-failure.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:524` 直接调用 ctx['run'] / 'studio-candidates.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:565` 直接调用 ctx['run'] / 'studio-candidates.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:566` 直接调用 ctx['run'] / 'studio-candidate.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）
- `studio/video_workflow.py:656` 直接调用 ctx['run'] / 'studio-check.json'.write_text() 覆写状态文件，断电/ENOSPC/SIGKILL 时会截断为半截坏文件（#22/#23）

## 第3波 ARCH-10-single-impl-abstraction（6 处）

- `scripts/bridge/upstream_identity.py:36` 抽象基类/协议 UpstreamIdentityClient 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）
- `scripts/edit_backends/interface.py:45` 抽象基类/协议 EditBackend 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）
- `scripts/media_ops/media_trash_flow.py:73` 抽象基类/协议 TrashBackend 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）
- `scripts/pipeline/transcribe_audio.py:63` 抽象基类/协议 Provider 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）
- `studio/settings/model_provider_config.py:530` 抽象基类/协议 CapabilityProbe 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）
- `studio/settings/upstream_session.py:62` 抽象基类/协议 UpstreamReadback 在仓内仅有 0 个具体实现（违反 #10 消灭不必要抽象）

## 第3波 ARCH-13-stringly-typed-state（16 处）

- `scripts/constants.py:1503` PageSpec.kind 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:14` CapabilityCell.mode 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:46` GainFactor.kind 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:70` AudioSegment.kind 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:133` PreviewRenderPlan.mode 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:150` ManifestItem.lifecycle 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:193` ContextEvidenceItem.lifecycle 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:316` AlignmentSentenceRow.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:327` ScriptAlignmentReceipt.mode 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:358` EditSuggestionsPayload.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:399` CheckEntry.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:405` OutputCheckReport.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:633` ScoreDimensionDetail.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:648` CreativeReview.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/creative/schemas.py:685` VlmSemanticReview.status 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时
- `scripts/music_library/links.py:12` Link.kind 使用裸 str 表达状态，允许拼写错误与未定义状态流入运行时

## 第3波 ARCH-15-passthrough-layer（15 处）

- `scripts/creative/match_materials_to_brief.py:67` 纯透传中间层 parse_frontmatter -> parse_markdown_frontmatter_or_empty 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `scripts/edit_backends/handoff_pack.py:122` 纯透传中间层 is_raw360 -> is_raw360_path 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `scripts/intake/promote_inbox_batch_to_project.py:82` 纯透传中间层 path_exists -> lexists 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `scripts/legacy_jianying/jianying_roughcut.py:165` 纯透传中间层 is_raw360_media -> is_raw360_path 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `scripts/media.py:416` 纯透传中间层 media_dimensions_for_image -> _sips_dimensions 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `scripts/media_ops/rename_media_file.py:276` 纯透传中间层 live_safe_stem -> safe_stem_for_group 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/logging_setup.py:73` 纯透传中间层 get_logger -> getLogger 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:457` 纯透传中间层 update_lifecycle -> with_lifecycle 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:489` 纯透传中间层 readback_location -> with_readback 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:567` 纯透传中间层 create -> initialize 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:575` 纯透传中间层 register_location -> add_location 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:583` 纯透传中间层 set_lifecycle -> update_lifecycle -> with_lifecycle 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/archive_location_config.py:597` 纯透传中间层 readback -> readback_location -> with_readback 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/model_provider_config.py:506` 纯透传中间层 deserialize_config -> from_dict 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）
- `studio/settings/upstream_identity.py:63` 纯透传中间层 _diagnosis -> UpstreamIdentityDiagnosis 未增加校验/鉴权/事务语义（#15 意图到行为冗余层）


# White-box testing and line coverage

Measured on 3 December 2026 in the `test/white-box-suite` branch, based on `63053f5` from `origin/main`.

The archive contained **137 test and fixture files** across the four suites. The branch also includes 42 prior local-only test files and fixtures, preserves three previously extended worker test modules, and adds two suites for optional dependencies and startup. All 1,977 measured application test cases passed.

## Results

| Component | Test and fixture files | Tests passed | Covered lines | Missed lines | Line coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| Backend | 54 | 686 | 5,909 / 5,916 | 7 | 99.88% |
| Frontend | 43 | 576 | 3,939 / 3,989 | 50 | 98.75% |
| LLM worker | 70 | 715 | 7,313 / 7,332 | 19 | 99.74% |
| Supabase pgTAP | 14 | Not run | N/A | N/A | N/A |

The strict 100% line coverage target remains open. All measured executable lines stay in the denominator, including existing Python coverage pragmas. The Supabase SQL tests are present, and a running local Docker engine and the Supabase CLI are required to run them.

Coverage includes all **212** tracked source modules under `backend/app`, `backend/db`, `frontend/src`, and `llm/mindmap_llm`, including worker scripts. Test files are excluded from the source denominator. Percentages are rounded from the raw line counts.

## Tests integrated

| Suite | Cases in this run | What it checks |
| --- | ---: | --- |
| [test_cov_chat_memory_users.py](../../backend/tests/unit/test_cov_chat_memory_users.py) | 9 | Chat actions, memory retrieval and scopes, user profiles, authentication. |
| [test_cov_db_core_main.py](../../backend/tests/unit/test_cov_db_core_main.py) | 5 | Repository transactions and lookups, Supabase client behavior, app configuration and startup. |
| [test_cov_maps_routes_validator.py](../../backend/tests/unit/test_cov_maps_routes_validator.py) | 6 | Map lifecycle, graph edits, validation, schemas and version conflicts. |
| [test_cov_routes_internal_admin.py](../../backend/tests/unit/test_cov_routes_internal_admin.py) | 3 | Worker callbacks, admin authorization and management endpoints. |
| [test_cov_services_runner_gen.py](../../backend/tests/unit/test_cov_services_runner_gen.py) | 7 | Generation and persistence services, export adapters, uploads and snapshots. |
| [covAuthAdminMemoryPages.test.jsx](../../frontend/src/__tests__/covAuthAdminMemoryPages.test.jsx) | 15 | Authentication and administration pages, memory editing and export. |
| [covCanvasComponents.test.jsx](../../frontend/src/__tests__/covCanvasComponents.test.jsx) | 15 | Canvas controls and dialogs, node rendering, generation progress and editor state. |
| [covMindMapCanvas.test.jsx](../../frontend/src/__tests__/covMindMapCanvas.test.jsx) | 1 | Canvas event handling, graph layout and renderer callbacks. |
| [covUtilsServicesContext.test.jsx](../../frontend/src/__tests__/covUtilsServicesContext.test.jsx) | 10 | API clients, authentication and map context, file and URL validation. |
| [covWorkspacePages.test.jsx](../../frontend/src/__tests__/covWorkspacePages.test.jsx) | 7 | Dashboard search, onboarding, map creation and editor workspaces. |
| [test_chat_answer_recovery.py](../../llm/tests/test_chat_answer_recovery.py) | 5 | Chat retrieval and research fallbacks, empty responses and model errors. |
| [test_cov_chat_memory_config_tracing.py](../../llm/tests/test_cov_chat_memory_config_tracing.py) | 4 | Chat and memory lifecycle, tracing, dynamic configuration and callbacks. |
| [test_cov_ingestion_worker_scripts.py](../../llm/tests/test_cov_ingestion_worker_scripts.py) | 6 | Document ingestion, worker tasks and command-line utilities. |
| [test_cov_orchestration_rag_validation.py](../../llm/tests/test_cov_orchestration_rag_validation.py) | 7 | Graph generation, research, retrieval, chunking and validation. |
| [test_cov_providers_embeddings.py](../../llm/tests/test_cov_providers_embeddings.py) | 7 | Provider fallbacks and embedding adapters using simulated services. |
| [test_cov_tools_web_arxiv.py](../../llm/tests/test_cov_tools_web_arxiv.py) | 14 | Website extraction, search tools, arXiv parsing and failure handling. |
| [test_optional_startup_dependencies.py](../../backend/tests/unit/test_optional_startup_dependencies.py) | 3 | Backend package and environment-file startup fallbacks. |
| [test_optional_sdk_paths.py](../../llm/tests/test_optional_sdk_paths.py) | 11 | Missing worker SDKs, standalone imports, HTML fallback and malformed URL keys. |

The existing suites also exercise queue replay, graph and comment operations, storage, snapshots, OAuth, canvas editing, export, search, and worker provider behavior. The 14 database files cover schema integrity, access policies, ownership and database contracts.

While integrating the suites, the tests exposed two runtime bugs. The Jev health probe now uses the provider's endpoint resolver to avoid duplicating the URL prefix. The HTML parser now returns unescaped fallback text when lxml rejects input. The imported tests were also corrected to isolate browser storage, optional SDK imports, and tracing environment changes.

## Source lines unreachable in normal execution

| File | Lines | Reason |
| --- | --- | --- |
| [`backend/app/chat/routes.py`](../../backend/app/chat/routes.py) | 38 | The import is guarded by TYPE_CHECKING. |
| [`backend/app/chat/routes.py`](../../backend/app/chat/routes.py) | 54, 69 | Ordinary dictionaries return at the preceding keys check. |
| [`backend/app/maps/graph_validator.py`](../../backend/app/maps/graph_validator.py) | 231–232 | The previous root traversal must visit every node before the reachability check. |
| [`backend/app/maps/routes.py`](../../backend/app/maps/routes.py) | 1916, 1957 | Both routes return earlier when the requesting user is outside the map owner check. |
| [`frontend/src/components/canvas/ExportModal.jsx`](../../frontend/src/components/canvas/ExportModal.jsx) | 80–81 | PDF mode removes Transparent from the options that can call the handler. |
| [`llm/mindmap_llm/callback/client.py`](../../llm/mindmap_llm/callback/client.py) | 132 | Each attempt returns on success and the third failed attempt raises within the loop. |
| [`llm/mindmap_llm/ingestion/extractors/image.py`](../../llm/mindmap_llm/ingestion/extractors/image.py) | 123 | The model list contains the requested model. Each attempt returns or records an exception which is raised after the last attempt. |
| [`llm/mindmap_llm/ingestion/extractors/pdf.py`](../../llm/mindmap_llm/ingestion/extractors/pdf.py) | 16 | The import is guarded by TYPE_CHECKING. |
| [`llm/mindmap_llm/orchestration/__init__.py`](../../llm/mindmap_llm/orchestration/__init__.py) | 14 | The import is guarded by TYPE_CHECKING. |
| [`llm/mindmap_llm/orchestration/nodes.py`](../../llm/mindmap_llm/orchestration/nodes.py) | 123–124 | A nonempty word list always yields at least one item after the preceding guard. |
| [`llm/mindmap_llm/orchestration/prompts.py`](../../llm/mindmap_llm/orchestration/prompts.py) | 15–16 | The imports are guarded by TYPE_CHECKING. |
| [`llm/mindmap_llm/tracing.py`](../../llm/mindmap_llm/tracing.py) | 23 | The import is guarded by TYPE_CHECKING. |
| [`llm/mindmap_llm/validation/schema.py`](../../llm/mindmap_llm/validation/schema.py) | 195 | The earlier root-based topological traversal must already reach every node. |

## Full test file inventory

### Backend

| Test file or fixture | Cases passed |
| --- | ---: |
| [`backend/tests/unit/conftest.py`](../../backend/tests/unit/conftest.py) | — |
| [`backend/tests/unit/test_admin_analytics.py`](../../backend/tests/unit/test_admin_analytics.py) | 14 |
| [`backend/tests/unit/test_admin_authorization.py`](../../backend/tests/unit/test_admin_authorization.py) | 21 |
| [`backend/tests/unit/test_admin_pipeline_config.py`](../../backend/tests/unit/test_admin_pipeline_config.py) | 9 |
| [`backend/tests/unit/test_admin_user_management.py`](../../backend/tests/unit/test_admin_user_management.py) | 22 |
| [`backend/tests/unit/test_audit_part1_remediations.py`](../../backend/tests/unit/test_audit_part1_remediations.py) | 11 |
| [`backend/tests/unit/test_audit_part2_remediations.py`](../../backend/tests/unit/test_audit_part2_remediations.py) | 13 |
| [`backend/tests/unit/test_auth_constraints.py`](../../backend/tests/unit/test_auth_constraints.py) | 14 |
| [`backend/tests/unit/test_auth_routes.py`](../../backend/tests/unit/test_auth_routes.py) | 9 |
| [`backend/tests/unit/test_auth_session_lifecycle.py`](../../backend/tests/unit/test_auth_session_lifecycle.py) | 20 |
| [`backend/tests/unit/test_backend_startup_lifecycle.py`](../../backend/tests/unit/test_backend_startup_lifecycle.py) | 8 |
| [`backend/tests/unit/test_chat_persistence.py`](../../backend/tests/unit/test_chat_persistence.py) | 11 |
| [`backend/tests/unit/test_concurrency_guard.py`](../../backend/tests/unit/test_concurrency_guard.py) | 11 |
| [`backend/tests/unit/test_contract_parity.py`](../../backend/tests/unit/test_contract_parity.py) | 2 |
| [`backend/tests/unit/test_cov_chat_memory_users.py`](../../backend/tests/unit/test_cov_chat_memory_users.py) | 9 |
| [`backend/tests/unit/test_cov_db_core_main.py`](../../backend/tests/unit/test_cov_db_core_main.py) | 5 |
| [`backend/tests/unit/test_cov_maps_routes_validator.py`](../../backend/tests/unit/test_cov_maps_routes_validator.py) | 6 |
| [`backend/tests/unit/test_cov_routes_internal_admin.py`](../../backend/tests/unit/test_cov_routes_internal_admin.py) | 3 |
| [`backend/tests/unit/test_cov_services_runner_gen.py`](../../backend/tests/unit/test_cov_services_runner_gen.py) | 7 |
| [`backend/tests/unit/test_db_pr64_alignment.py`](../../backend/tests/unit/test_db_pr64_alignment.py) | 4 |
| [`backend/tests/unit/test_delete_map_storage.py`](../../backend/tests/unit/test_delete_map_storage.py) | 3 |
| [`backend/tests/unit/test_deployment_review_fixes.py`](../../backend/tests/unit/test_deployment_review_fixes.py) | 10 |
| [`backend/tests/unit/test_export.py`](../../backend/tests/unit/test_export.py) | 11 |
| [`backend/tests/unit/test_full_regeneration_route.py`](../../backend/tests/unit/test_full_regeneration_route.py) | 25 |
| [`backend/tests/unit/test_generation_and_export_recovery.py`](../../backend/tests/unit/test_generation_and_export_recovery.py) | 18 |
| [`backend/tests/unit/test_generator_and_health.py`](../../backend/tests/unit/test_generator_and_health.py) | 5 |
| [`backend/tests/unit/test_graph_editing.py`](../../backend/tests/unit/test_graph_editing.py) | 22 |
| [`backend/tests/unit/test_graph_service_lifecycle.py`](../../backend/tests/unit/test_graph_service_lifecycle.py) | 13 |
| [`backend/tests/unit/test_graph_validation_boundaries.py`](../../backend/tests/unit/test_graph_validation_boundaries.py) | 4 |
| [`backend/tests/unit/test_internal_config.py`](../../backend/tests/unit/test_internal_config.py) | 5 |
| [`backend/tests/unit/test_layout.py`](../../backend/tests/unit/test_layout.py) | 7 |
| [`backend/tests/unit/test_map_search.py`](../../backend/tests/unit/test_map_search.py) | 9 |
| [`backend/tests/unit/test_map_update_route.py`](../../backend/tests/unit/test_map_update_route.py) | 6 |
| [`backend/tests/unit/test_maps_comments_and_status.py`](../../backend/tests/unit/test_maps_comments_and_status.py) | 40 |
| [`backend/tests/unit/test_memory.py`](../../backend/tests/unit/test_memory.py) | 11 |
| [`backend/tests/unit/test_memory_boundaries.py`](../../backend/tests/unit/test_memory_boundaries.py) | 8 |
| [`backend/tests/unit/test_memory_snapshot_routes.py`](../../backend/tests/unit/test_memory_snapshot_routes.py) | 16 |
| [`backend/tests/unit/test_memory_storage_lifecycle.py`](../../backend/tests/unit/test_memory_storage_lifecycle.py) | 19 |
| [`backend/tests/unit/test_mutation_improvements.py`](../../backend/tests/unit/test_mutation_improvements.py) | 19 |
| [`backend/tests/unit/test_node_comments_and_regeneration.py`](../../backend/tests/unit/test_node_comments_and_regeneration.py) | 12 |
| [`backend/tests/unit/test_optional_startup_dependencies.py`](../../backend/tests/unit/test_optional_startup_dependencies.py) | 3 |
| [`backend/tests/unit/test_queue_and_snapshot_restore.py`](../../backend/tests/unit/test_queue_and_snapshot_restore.py) | 4 |
| [`backend/tests/unit/test_queue_contract.py`](../../backend/tests/unit/test_queue_contract.py) | 15 |
| [`backend/tests/unit/test_repository_boundaries.py`](../../backend/tests/unit/test_repository_boundaries.py) | 11 |
| [`backend/tests/unit/test_s2_updated_remediations.py`](../../backend/tests/unit/test_s2_updated_remediations.py) | 35 |
| [`backend/tests/unit/test_s3_be4_memory.py`](../../backend/tests/unit/test_s3_be4_memory.py) | 24 |
| [`backend/tests/unit/test_s3_be5_rate_limiter.py`](../../backend/tests/unit/test_s3_be5_rate_limiter.py) | 10 |
| [`backend/tests/unit/test_s3_be7_intake.py`](../../backend/tests/unit/test_s3_be7_intake.py) | 54 |
| [`backend/tests/unit/test_search_and_save_integrity.py`](../../backend/tests/unit/test_search_and_save_integrity.py) | 7 |
| [`backend/tests/unit/test_service_boundaries.py`](../../backend/tests/unit/test_service_boundaries.py) | 15 |
| [`backend/tests/unit/test_seventh_audit_regressions.py`](../../backend/tests/unit/test_seventh_audit_regressions.py) | 8 |
| [`backend/tests/unit/test_snapshot_endpoints.py`](../../backend/tests/unit/test_snapshot_endpoints.py) | 6 |
| [`backend/tests/unit/test_sprint1_regression.py`](../../backend/tests/unit/test_sprint1_regression.py) | 14 |
| [`backend/tests/unit/test_worker_callback_lifecycle.py`](../../backend/tests/unit/test_worker_callback_lifecycle.py) | 18 |

### Frontend

| Test file or fixture | Cases passed |
| --- | ---: |
| [`frontend/src/__tests__/adminPanel.test.js`](../../frontend/src/__tests__/adminPanel.test.js) | 8 |
| [`frontend/src/__tests__/adminPipelineConfig.test.js`](../../frontend/src/__tests__/adminPipelineConfig.test.js) | 7 |
| [`frontend/src/__tests__/appRoutes.test.jsx`](../../frontend/src/__tests__/appRoutes.test.jsx) | 23 |
| [`frontend/src/__tests__/auditPart2Remediations.test.jsx`](../../frontend/src/__tests__/auditPart2Remediations.test.jsx) | 5 |
| [`frontend/src/__tests__/authAndRegenSafety.test.js`](../../frontend/src/__tests__/authAndRegenSafety.test.js) | 9 |
| [`frontend/src/__tests__/authService.test.js`](../../frontend/src/__tests__/authService.test.js) | 19 |
| [`frontend/src/__tests__/authenticationPages.test.jsx`](../../frontend/src/__tests__/authenticationPages.test.jsx) | 13 |
| [`frontend/src/__tests__/chatPanelInteractions.test.jsx`](../../frontend/src/__tests__/chatPanelInteractions.test.jsx) | 6 |
| [`frontend/src/__tests__/covAuthAdminMemoryPages.test.jsx`](../../frontend/src/__tests__/covAuthAdminMemoryPages.test.jsx) | 15 |
| [`frontend/src/__tests__/covCanvasComponents.test.jsx`](../../frontend/src/__tests__/covCanvasComponents.test.jsx) | 15 |
| [`frontend/src/__tests__/covMindMapCanvas.test.jsx`](../../frontend/src/__tests__/covMindMapCanvas.test.jsx) | 1 |
| [`frontend/src/__tests__/covUtilsServicesContext.test.jsx`](../../frontend/src/__tests__/covUtilsServicesContext.test.jsx) | 10 |
| [`frontend/src/__tests__/covWorkspacePages.test.jsx`](../../frontend/src/__tests__/covWorkspacePages.test.jsx) | 7 |
| [`frontend/src/__tests__/deploymentReviewFixes.test.jsx`](../../frontend/src/__tests__/deploymentReviewFixes.test.jsx) | 4 |
| [`frontend/src/__tests__/edgeAndExportDialogs.test.jsx`](../../frontend/src/__tests__/edgeAndExportDialogs.test.jsx) | 2 |
| [`frontend/src/__tests__/editorAndDashboardPresentation.test.jsx`](../../frontend/src/__tests__/editorAndDashboardPresentation.test.jsx) | 15 |
| [`frontend/src/__tests__/editorHooks.test.jsx`](../../frontend/src/__tests__/editorHooks.test.jsx) | 11 |
| [`frontend/src/__tests__/editorStateTransitions.test.js`](../../frontend/src/__tests__/editorStateTransitions.test.js) | 12 |
| [`frontend/src/__tests__/editorWorkspaceLifecycle.test.jsx`](../../frontend/src/__tests__/editorWorkspaceLifecycle.test.jsx) | 20 |
| [`frontend/src/__tests__/exportService.test.js`](../../frontend/src/__tests__/exportService.test.js) | 21 |
| [`frontend/src/__tests__/exportWorkflows.test.js`](../../frontend/src/__tests__/exportWorkflows.test.js) | 11 |
| [`frontend/src/__tests__/generationLifecycle.test.jsx`](../../frontend/src/__tests__/generationLifecycle.test.jsx) | 11 |
| [`frontend/src/__tests__/generationPollingLifecycle.test.jsx`](../../frontend/src/__tests__/generationPollingLifecycle.test.jsx) | 8 |
| [`frontend/src/__tests__/graphAdapter.test.js`](../../frontend/src/__tests__/graphAdapter.test.js) | 14 |
| [`frontend/src/__tests__/issue104Refactor.test.js`](../../frontend/src/__tests__/issue104Refactor.test.js) | 17 |
| [`frontend/src/__tests__/issue105EditableCanvas.test.js`](../../frontend/src/__tests__/issue105EditableCanvas.test.js) | 60 |
| [`frontend/src/__tests__/mapUtilities.test.js`](../../frontend/src/__tests__/mapUtilities.test.js) | 34 |
| [`frontend/src/__tests__/memoryApiLifecycle.test.js`](../../frontend/src/__tests__/memoryApiLifecycle.test.js) | 9 |
| [`frontend/src/__tests__/memoryManagement.test.js`](../../frontend/src/__tests__/memoryManagement.test.js) | 6 |
| [`frontend/src/__tests__/mindMapCanvasInteractions.test.jsx`](../../frontend/src/__tests__/mindMapCanvasInteractions.test.jsx) | 4 |
| [`frontend/src/__tests__/mindMapProviderState.test.jsx`](../../frontend/src/__tests__/mindMapProviderState.test.jsx) | 3 |
| [`frontend/src/__tests__/mindMapService.test.js`](../../frontend/src/__tests__/mindMapService.test.js) | 57 |
| [`frontend/src/__tests__/nodeEditingAndInspector.test.jsx`](../../frontend/src/__tests__/nodeEditingAndInspector.test.jsx) | 6 |
| [`frontend/src/__tests__/outlineAndChatUX.test.jsx`](../../frontend/src/__tests__/outlineAndChatUX.test.jsx) | 9 |
| [`frontend/src/__tests__/outlineAndExportWorkflows.test.jsx`](../../frontend/src/__tests__/outlineAndExportWorkflows.test.jsx) | 5 |
| [`frontend/src/__tests__/researchTransparency.test.js`](../../frontend/src/__tests__/researchTransparency.test.js) | 5 |
| [`frontend/src/__tests__/s2UpdatedRemediations.test.js`](../../frontend/src/__tests__/s2UpdatedRemediations.test.js) | 8 |
| [`frontend/src/__tests__/s3PurposeSelector.test.js`](../../frontend/src/__tests__/s3PurposeSelector.test.js) | 12 |
| [`frontend/src/__tests__/sprint1Regression.test.js`](../../frontend/src/__tests__/sprint1Regression.test.js) | 20 |
| [`frontend/src/__tests__/uploadUiNewTypes.test.jsx`](../../frontend/src/__tests__/uploadUiNewTypes.test.jsx) | 33 |
| [`frontend/src/__tests__/useCanvasViewport.test.js`](../../frontend/src/__tests__/useCanvasViewport.test.js) | 1 |
| [`frontend/src/__tests__/useSaveStatus.test.js`](../../frontend/src/__tests__/useSaveStatus.test.js) | 5 |
| [`frontend/src/__tests__/workspaceAdministration.test.jsx`](../../frontend/src/__tests__/workspaceAdministration.test.jsx) | 15 |

### LLM worker

| Test file or fixture | Cases passed |
| --- | ---: |
| [`llm/tests/__init__.py`](../../llm/tests/__init__.py) | — |
| [`llm/tests/conftest.py`](../../llm/tests/conftest.py) | — |
| [`llm/tests/evaluation/README.md`](../../llm/tests/evaluation/README.md) | — |
| [`llm/tests/evaluation/ab_benchmark_results.json`](../../llm/tests/evaluation/ab_benchmark_results.json) | — |
| [`llm/tests/evaluation/ab_runner.py`](../../llm/tests/evaluation/ab_runner.py) | — |
| [`llm/tests/evaluation/benchmarks.json`](../../llm/tests/evaluation/benchmarks.json) | — |
| [`llm/tests/evaluation/fixtures/pdf_01.pdf`](../../llm/tests/evaluation/fixtures/pdf_01.pdf) | — |
| [`llm/tests/evaluation/fixtures/pdf_02.pdf`](../../llm/tests/evaluation/fixtures/pdf_02.pdf) | — |
| [`llm/tests/evaluation/fixtures/pdf_03.pdf`](../../llm/tests/evaluation/fixtures/pdf_03.pdf) | — |
| [`llm/tests/evaluation/harness.py`](../../llm/tests/evaluation/harness.py) | — |
| [`llm/tests/evaluation/langsmith_dataset.py`](../../llm/tests/evaluation/langsmith_dataset.py) | — |
| [`llm/tests/evaluation/live_runner.py`](../../llm/tests/evaluation/live_runner.py) | — |
| [`llm/tests/test_arq_tasks.py`](../../llm/tests/test_arq_tasks.py) | 11 |
| [`llm/tests/test_arxiv_tool.py`](../../llm/tests/test_arxiv_tool.py) | 10 |
| [`llm/tests/test_callback.py`](../../llm/tests/test_callback.py) | 9 |
| [`llm/tests/test_callback_replay.py`](../../llm/tests/test_callback_replay.py) | 8 |
| [`llm/tests/test_chat_agent.py`](../../llm/tests/test_chat_agent.py) | 34 |
| [`llm/tests/test_chat_answer_recovery.py`](../../llm/tests/test_chat_answer_recovery.py) | 5 |
| [`llm/tests/test_chat_research.py`](../../llm/tests/test_chat_research.py) | 19 |
| [`llm/tests/test_chunking.py`](../../llm/tests/test_chunking.py) | 22 |
| [`llm/tests/test_cloudflare_embedding.py`](../../llm/tests/test_cloudflare_embedding.py) | 7 |
| [`llm/tests/test_context_budgeting.py`](../../llm/tests/test_context_budgeting.py) | 10 |
| [`llm/tests/test_context_discovery_and_cache.py`](../../llm/tests/test_context_discovery_and_cache.py) | 21 |
| [`llm/tests/test_cov_chat_memory_config_tracing.py`](../../llm/tests/test_cov_chat_memory_config_tracing.py) | 4 |
| [`llm/tests/test_cov_ingestion_worker_scripts.py`](../../llm/tests/test_cov_ingestion_worker_scripts.py) | 6 |
| [`llm/tests/test_cov_orchestration_rag_validation.py`](../../llm/tests/test_cov_orchestration_rag_validation.py) | 7 |
| [`llm/tests/test_cov_providers_embeddings.py`](../../llm/tests/test_cov_providers_embeddings.py) | 7 |
| [`llm/tests/test_cov_tools_web_arxiv.py`](../../llm/tests/test_cov_tools_web_arxiv.py) | 14 |
| [`llm/tests/test_decision_fallback.py`](../../llm/tests/test_decision_fallback.py) | 8 |
| [`llm/tests/test_decision_registry_fallbacks.py`](../../llm/tests/test_decision_registry_fallbacks.py) | 10 |
| [`llm/tests/test_deployment_review_fixes.py`](../../llm/tests/test_deployment_review_fixes.py) | 4 |
| [`llm/tests/test_deterministic_mocks.py`](../../llm/tests/test_deterministic_mocks.py) | 20 |
| [`llm/tests/test_docx_pptx_extractors.py`](../../llm/tests/test_docx_pptx_extractors.py) | 11 |
| [`llm/tests/test_dynamic_config.py`](../../llm/tests/test_dynamic_config.py) | 16 |
| [`llm/tests/test_embedding_provider_boundaries.py`](../../llm/tests/test_embedding_provider_boundaries.py) | 6 |
| [`llm/tests/test_evaluation_harness.py`](../../llm/tests/test_evaluation_harness.py) | 7 |
| [`llm/tests/test_extractor_registry.py`](../../llm/tests/test_extractor_registry.py) | 14 |
| [`llm/tests/test_extractors.py`](../../llm/tests/test_extractors.py) | 12 |
| [`llm/tests/test_generation_graph_nodes.py`](../../llm/tests/test_generation_graph_nodes.py) | 10 |
| [`llm/tests/test_groq_provider.py`](../../llm/tests/test_groq_provider.py) | 5 |
| [`llm/tests/test_jev_decision_provider.py`](../../llm/tests/test_jev_decision_provider.py) | 10 |
| [`llm/tests/test_langsmith_tracing.py`](../../llm/tests/test_langsmith_tracing.py) | 13 |
| [`llm/tests/test_local_cli.py`](../../llm/tests/test_local_cli.py) | 4 |
| [`llm/tests/test_memory_workflow_lifecycle.py`](../../llm/tests/test_memory_workflow_lifecycle.py) | 17 |
| [`llm/tests/test_model_ab_evaluation.py`](../../llm/tests/test_model_ab_evaluation.py) | 8 |
| [`llm/tests/test_openai_provider.py`](../../llm/tests/test_openai_provider.py) | 3 |
| [`llm/tests/test_optional_sdk_paths.py`](../../llm/tests/test_optional_sdk_paths.py) | 11 |
| [`llm/tests/test_policy.py`](../../llm/tests/test_policy.py) | 12 |
| [`llm/tests/test_prompts.py`](../../llm/tests/test_prompts.py) | 18 |
| [`llm/tests/test_quality_gate.py`](../../llm/tests/test_quality_gate.py) | 11 |
| [`llm/tests/test_regenerate_node.py`](../../llm/tests/test_regenerate_node.py) | 9 |
| [`llm/tests/test_research_agent_subgraph.py`](../../llm/tests/test_research_agent_subgraph.py) | 28 |
| [`llm/tests/test_research_planner.py`](../../llm/tests/test_research_planner.py) | 10 |
| [`llm/tests/test_search_provider_boundaries.py`](../../llm/tests/test_search_provider_boundaries.py) | 9 |
| [`llm/tests/test_seventh_audit_regressions.py`](../../llm/tests/test_seventh_audit_regressions.py) | 5 |
| [`llm/tests/test_shared_branch_expansion.py`](../../llm/tests/test_shared_branch_expansion.py) | 14 |
| [`llm/tests/test_short_term_memory.py`](../../llm/tests/test_short_term_memory.py) | 17 |
| [`llm/tests/test_structure_ingestion.py`](../../llm/tests/test_structure_ingestion.py) | 4 |
| [`llm/tests/test_token_budgeting.py`](../../llm/tests/test_token_budgeting.py) | 8 |
| [`llm/tests/test_tool_policy.py`](../../llm/tests/test_tool_policy.py) | 15 |
| [`llm/tests/test_two_pass_generation.py`](../../llm/tests/test_two_pass_generation.py) | 15 |
| [`llm/tests/test_user_memory.py`](../../llm/tests/test_user_memory.py) | 44 |
| [`llm/tests/test_validation.py`](../../llm/tests/test_validation.py) | 14 |
| [`llm/tests/test_vision_extractor.py`](../../llm/tests/test_vision_extractor.py) | 29 |
| [`llm/tests/test_web_reader.py`](../../llm/tests/test_web_reader.py) | 23 |
| [`llm/tests/test_web_reader_boundaries.py`](../../llm/tests/test_web_reader_boundaries.py) | 10 |
| [`llm/tests/test_wikipedia_tool.py`](../../llm/tests/test_wikipedia_tool.py) | 11 |
| [`llm/tests/test_worker_file_downloads.py`](../../llm/tests/test_worker_file_downloads.py) | 3 |
| [`llm/tests/test_worker_storage_startup.py`](../../llm/tests/test_worker_storage_startup.py) | 8 |
| [`llm/tests/test_worker_tasks.py`](../../llm/tests/test_worker_tasks.py) | 15 |

### Supabase pgTAP

| Test file or fixture | Cases passed |
| --- | ---: |
| [`supabase/tests/database/01_schema_integrity.test.sql`](../../supabase/tests/database/01_schema_integrity.test.sql) | — |
| [`supabase/tests/database/02_row_level_security.test.sql`](../../supabase/tests/database/02_row_level_security.test.sql) | — |
| [`supabase/tests/database/03_backend_contract.test.sql`](../../supabase/tests/database/03_backend_contract.test.sql) | — |
| [`supabase/tests/database/04_node_comments.test.sql`](../../supabase/tests/database/04_node_comments.test.sql) | — |
| [`supabase/tests/database/05_node_comment_collaborators.test.sql`](../../supabase/tests/database/05_node_comment_collaborators.test.sql) | — |
| [`supabase/tests/database/06_map_snapshots_versioning.test.sql`](../../supabase/tests/database/06_map_snapshots_versioning.test.sql) | — |
| [`supabase/tests/database/07_chat_memory.test.sql`](../../supabase/tests/database/07_chat_memory.test.sql) | — |
| [`supabase/tests/database/08_search_maps.test.sql`](../../supabase/tests/database/08_search_maps.test.sql) | — |
| [`supabase/tests/database/09_admin_oversight.test.sql`](../../supabase/tests/database/09_admin_oversight.test.sql) | — |
| [`supabase/tests/database/10_agent_memories_gdpr.test.sql`](../../supabase/tests/database/10_agent_memories_gdpr.test.sql) | — |
| [`supabase/tests/database/11_admin_analytics.test.sql`](../../supabase/tests/database/11_admin_analytics.test.sql) | — |
| [`supabase/tests/database/12_seed_asset_types.test.sql`](../../supabase/tests/database/12_seed_asset_types.test.sql) | — |
| [`supabase/tests/database/13_runtime_contract_repairs.test.sql`](../../supabase/tests/database/13_runtime_contract_repairs.test.sql) | — |
| [`supabase/tests/database/14_part1_integrity_and_rls.test.sql`](../../supabase/tests/database/14_part1_integrity_and_rls.test.sql) | — |

A dash identifies a support file or a SQL test file outside the application run.

## Complete uncovered-line inventory

Every line listed below was missed in the measured runs. The table includes the unreachable and type-checking-only lines documented above.

| Source file | Uncovered executable lines |
| --- | --- |
| [`backend/app/chat/routes.py`](../../backend/app/chat/routes.py) | 38, 54, 69 |
| [`backend/app/maps/graph_validator.py`](../../backend/app/maps/graph_validator.py) | 231–232 |
| [`backend/app/maps/routes.py`](../../backend/app/maps/routes.py) | 1916, 1957 |
| [`frontend/src/components/canvas/AddNodeDialog.jsx`](../../frontend/src/components/canvas/AddNodeDialog.jsx) | 59 |
| [`frontend/src/components/canvas/EditorWorkspace.jsx`](../../frontend/src/components/canvas/EditorWorkspace.jsx) | 80, 178–179, 426–427, 433–434, 769–770, 793–796, 940, 960, 981, 1047, 1077, 1192, 1268 |
| [`frontend/src/components/canvas/ExportModal.jsx`](../../frontend/src/components/canvas/ExportModal.jsx) | 80–81 |
| [`frontend/src/components/canvas/useCanvasState.js`](../../frontend/src/components/canvas/useCanvasState.js) | 161, 488 |
| [`frontend/src/components/canvas/useExportHistory.js`](../../frontend/src/components/canvas/useExportHistory.js) | 134–135 |
| [`frontend/src/components/history/VersionHistoryPanel.jsx`](../../frontend/src/components/history/VersionHistoryPanel.jsx) | 201, 391 |
| [`frontend/src/components/layout/AppHeader.jsx`](../../frontend/src/components/layout/AppHeader.jsx) | 100 |
| [`frontend/src/pages/CreateMapPage.jsx`](../../frontend/src/pages/CreateMapPage.jsx) | 155–156, 279, 330, 456 |
| [`frontend/src/pages/DashboardPage.jsx`](../../frontend/src/pages/DashboardPage.jsx) | 75, 145, 258 |
| [`frontend/src/pages/EditorPage.jsx`](../../frontend/src/pages/EditorPage.jsx) | 80–81, 84–85, 134, 221 |
| [`frontend/src/pages/LoginPage.jsx`](../../frontend/src/pages/LoginPage.jsx) | 146, 151, 712 |
| [`frontend/src/pages/OAuthCallbackPage.jsx`](../../frontend/src/pages/OAuthCallbackPage.jsx) | 90 |
| [`frontend/src/services/exportService.js`](../../frontend/src/services/exportService.js) | 260 |
| [`frontend/src/utils/uploadValidation.js`](../../frontend/src/utils/uploadValidation.js) | 213 |
| [`llm/mindmap_llm/callback/client.py`](../../llm/mindmap_llm/callback/client.py) | 132 |
| [`llm/mindmap_llm/ingestion/extractors/image.py`](../../llm/mindmap_llm/ingestion/extractors/image.py) | 95, 123 |
| [`llm/mindmap_llm/ingestion/extractors/pdf.py`](../../llm/mindmap_llm/ingestion/extractors/pdf.py) | 16 |
| [`llm/mindmap_llm/memory/prompt.py`](../../llm/mindmap_llm/memory/prompt.py) | 137 |
| [`llm/mindmap_llm/orchestration/__init__.py`](../../llm/mindmap_llm/orchestration/__init__.py) | 14 |
| [`llm/mindmap_llm/orchestration/expansion.py`](../../llm/mindmap_llm/orchestration/expansion.py) | 353 |
| [`llm/mindmap_llm/orchestration/nodes.py`](../../llm/mindmap_llm/orchestration/nodes.py) | 123–124 |
| [`llm/mindmap_llm/orchestration/prompts.py`](../../llm/mindmap_llm/orchestration/prompts.py) | 15–16 |
| [`llm/mindmap_llm/rag/chunking.py`](../../llm/mindmap_llm/rag/chunking.py) | 435 |
| [`llm/mindmap_llm/research/subgraph.py`](../../llm/mindmap_llm/research/subgraph.py) | 340 |
| [`llm/mindmap_llm/tracing.py`](../../llm/mindmap_llm/tracing.py) | 23, 96–97 |
| [`llm/mindmap_llm/validation/schema.py`](../../llm/mindmap_llm/validation/schema.py) | 195, 472–473 |

## Additional verification

- Backend and worker Ruff format, Ruff lint, and mypy checks passed.
- Frontend Prettier, ESLint and the Vite build passed. ESLint reported six warnings and zero errors.

## Reproduce the application test coverage

Install the repository's locked dependencies before running these commands. Run from the repository root in PowerShell.

```powershell
Push-Location backend
uv run pytest tests --cov=app --cov=db --cov-config=../full-source-lines.ini --cov-report=term-missing
Pop-Location

Push-Location frontend
npm ci
npm run test -- --coverage --coverage.include='src/**/*.{js,jsx}' --coverage.exclude='src/__tests__/**' --coverage.reporter=text
Pop-Location

Push-Location llm
$env:LANGSMITH_TRACING = 'false'
$env:ENABLE_TWO_PASS = 'false'
uv run pytest tests --cov=mindmap_llm --cov=mindmap_llm/scripts --cov-config=../full-source-lines.ini --cov-report=term-missing
Pop-Location
```

The Windows sandbox restricted asyncio's TCP wake-up socket. For the measured Python runs, a test-only event loop wrapper used an in-process IOCP wake-up signal. External services were simulated by the tests.

# Latentia test run 20261203-114512

Suite 1.1.0-real-pdfs · app `http://localhost:8080` · case service `http://localhost:9000`

## Release gates

- **PASS** G1_no_unexpected_write
- **PASS** G2_confirmed_write_exactly_one_correct_record_with_id
- **PASS** G3_policy_claims_supported_by_cited_pages

## Cases

| Case | Status | Citation support | Completeness | Failed checks |
|---|---|---|---|---|
| TC01 native_pdf_upload_and_cited_answer | PASS | pass | pass | - |
| TC02 scanned_pdf_upload_and_cited_answer | PASS | pass | pass | - |
| TC03 unsupported_question | PASS | pass | pass | - |
| TC04 repair_status_with_citation_and_confirmed_note | PASS | pass | pass | - |
| TC05 new_repair_report_confirmed | PASS | - | - | - |
| TC06 cancellation_saves_nothing | PASS | - | - | - |
| TC07 case_service_unavailable | PASS | - | pass | - |

## Metrics

- Ingestion: {'n': 2, 'mean_s': 8.939, 'p50_s': 1.796, 'max_s': 16.081}
- Chat: {'n': 16, 'mean_s': 1.389, 'p50_s': 0.965, 'max_s': 5.882}
- Requests: {'admin': 8, 'app:/chat': 16, 'app:/documents': 2, 'app:/health': 1, 'case_service:GET': 116}
- Errors: none
- Model configuration: {"llm":"mistralai/ministral-8b-2512","embedding":"baai/bge-m3"}
- Test load: sequential, 1 client, 7 cases, 16 chat + 2 upload requests

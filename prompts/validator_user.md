# Validator round 5 v1

=RECORD PATH: {{ $json.record_path }}
RECORD FAMILY: {{ $json.record_family }}

FULL RECORD (context; a hypothesis to test, not evidence):
{{ $json.record_json }}

LINKED RECORDS (the records this record's ID fields point to):
{{ $json.linked_records_json }}

EXTRACTION INSTRUCTIONS (excerpt of the D2D prompt, if one was uploaded instead of a schema):
{{ $json.instructions_excerpt }}

FIELDS TO ASSESS ({{ $json.n_fields_for_ai }} fields - return exactly one verdict for EACH; in your answer 'field' is ONLY the text after 'field:', without number or value):
{{ $json.fields_list_text }}

PDF PAGES PROVIDED ({{ $json.pages_provided.join(', ') }} of {{ $json.total_pages }}; selected by: {{ $json.page_selection }}):
{{ $json.page_context }}

Return exactly {{ $json.n_fields_for_ai }} verdicts: one for every field in FIELDS TO ASSESS, none skipped, none added.
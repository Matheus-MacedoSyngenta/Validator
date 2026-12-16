// The js/ copies are the December 2026 audited n8n sources, byte-for-byte.
const fs = require("node:fs");
const path = require("node:path");
const { run } = require("./js/harness.js");

const runNode = (file, input, outputs = {}) =>
    run(path.join(__dirname, "js", file), [{ json: input }], outputs);

function inputProblems(d2d) {
    const unwrapped = Array.isArray(d2d) && d2d.length === 1 ? d2d[0] : d2d;
    const data = unwrapped?.response ?? unwrapped;
    const problem = (field_path, reason) => ({
        field_path, validation_status: "structural_error", severity: "major", check: "rule_based", reason,
    });
    if (!data || typeof data !== "object" || Array.isArray(data)) {
        return [problem("(document)", "The rule checks require a D2D record object.")];
    }
    const lists = ["materials", "test_activities", "organism_cohorts", "treatment_groups", "replicates",
        "analytical_methods", "statistical_methods", "document_objects", "derived_endpoints"];
    return lists.filter(k => data[k] != null && (!Array.isArray(data[k]) || data[k].some(
        row => row == null || typeof row !== "object" || Array.isArray(row))))
        .map(k => problem(k, "The audited rule checks require an array of record objects at this path."));
}

function stageOne(reading, normalized, inventory) {
    try {
        return runNode("s1_stage1.js", reading, {
            "Normalize Uploaded Files": [{ json: normalized }],
        })[0].json;
    } catch (error) {
        const findings = inputProblems(reading.d2d);
        if (!inventory || !findings.length || !(error instanceof TypeError || error instanceof SyntaxError)) throw error;
        return {
            report: { stage: "Stage 1 - Rule-based checks (no AI)", summary: {decision: "STOPPED - input problem"},
                input_control: [{check: "json_structure", result: "FAIL",
                    detail: "The audited stage could not process the shape of this output."}], findings },
            pages: reading.text, d2d: reading.d2d, uncertain_pages: reading.uncertain_pages,
            ocr_pages: reading.ocr_pages, d2d_schema_text: normalized.d2d_schema_text, stage1_findings: findings,
        };
    }
}

function inventoryFindings(stage1) {
    // Reuse the audited vocabulary, duplicate-ID and link checks without persisting review prompts.
    if (stage1.report.input_control.some(c => c.check === "json_structure" && c.result === "FAIL")) return [];
    const findings = [];
    for (const { json } of runNode("s2_build_units.js", stage1)) {
        for (const field of json.inventory) {
            for (const issue of field.rule_findings) {
                findings.push({ field_path: field.field_path, check: "rule_based", ...issue });
            }
            if (field.duplicate_id) {
                findings.push({ field_path: field.field_path, check: "rule_based",
                    validation_status: "structural_error", severity: "major",
                    reason: "Duplicate ID in the same ID field." });
            }
        }
    }
    return findings;
}

try {
    const { reading, normalized, inventory, units, final, format } = JSON.parse(fs.readFileSync(0, "utf8"));
    if (final) {
        const items = rows => rows.map(json => ({ json }));
        const report = run(path.join(__dirname, "js/s2_final_report.js"), items(final.answers), {
            "When Called by Stage 1": items([final.stage1]), "Build Review Units": items(final.units),
        })[0].json.report;
        process.stdout.write(JSON.stringify(report));
    } else if (format) {
        const result = runNode("s1_format_output.js", {}, {
            "Normalize Uploaded Files": [{ json: format }],
        })[0].json.formatted_output;
        if (result.values_unchanged_check !== "passed") throw new Error();
        process.stdout.write(JSON.stringify(result));
    } else if (units) {
        process.stdout.write(JSON.stringify(runNode("s2_build_units.js", units).map(item => item.json)));
    } else {
        const result = stageOne(reading, normalized, inventory);
        process.stdout.write(JSON.stringify(inventory ?
            { stage1: result, field_findings: inventoryFindings(result) } : result));
    }
} catch {
    // Node exception messages and stack traces can contain study values.
    process.exitCode = 1;
}

"""JSON Schema compliance and structured output verification evaluator."""

import json
import re
from typing import Any

from src.evalforge.evaluators.base import BaseEvaluator, MetricResult


class JsonSchemaEvaluator(BaseEvaluator):
    """Evaluates whether model output satisfies valid JSON syntax and strict schema rules."""

    name = "json_schema_compliance"
    version = "1.1.0"
    strategy = "deterministic"
    is_deterministic = True

    @classmethod
    def _validate_node(
        cls,
        value: Any,
        schema_node: dict[str, Any],
        path: str,
        missing_fields: list[str],
        type_errors: list[str],
    ) -> None:
        if "enum" in schema_node and isinstance(schema_node["enum"], list):
            if value not in schema_node["enum"]:
                type_errors.append(
                    f"Property '{path}' value {value!r} not in enum {schema_node['enum']}"
                )

        expected_type = schema_node.get("type")
        if expected_type == "string" and not isinstance(value, str):
            type_errors.append(f"Property '{path}' expected string, got {type(value).__name__}")
            return
        if expected_type == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            type_errors.append(f"Property '{path}' expected int, got {type(value).__name__}")
            return
        if expected_type == "number" and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            type_errors.append(f"Property '{path}' expected number, got {type(value).__name__}")
            return
        if expected_type == "boolean" and not isinstance(value, bool):
            type_errors.append(f"Property '{path}' expected boolean, got {type(value).__name__}")
            return
        if expected_type == "array":
            if not isinstance(value, list):
                type_errors.append(f"Property '{path}' expected array, got {type(value).__name__}")
                return
            item_schema = schema_node.get("items")
            if isinstance(item_schema, dict):
                for idx, item in enumerate(value):
                    cls._validate_node(item, item_schema, f"{path}[{idx}]", missing_fields, type_errors)
            return
        if expected_type == "object":
            if not isinstance(value, dict):
                type_errors.append(f"Property '{path}' expected object, got {type(value).__name__}")
                return

        if isinstance(value, dict):
            req = schema_node.get("required")
            if isinstance(req, list):
                for req_field in req:
                    if req_field not in value:
                        full_key = f"{path}.{req_field}" if path else str(req_field)
                        missing_fields.append(full_key)
            props = schema_node.get("properties")
            if isinstance(props, dict):
                for prop_name, prop_def in props.items():
                    if prop_name in value and isinstance(prop_def, dict):
                        child_path = f"{path}.{prop_name}" if path else prop_name
                        cls._validate_node(value[prop_name], prop_def, child_path, missing_fields, type_errors)

    @staticmethod
    def extract_json_str(text: str) -> str:
        """Extract JSON substring, stripping markdown code fences if present."""
        clean = text.strip()
        # Look for ```json ... ``` or ``` ... ```
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean, re.IGNORECASE)
        if fence_match:
            return fence_match.group(1).strip()
        # Look for first { or [ to last } or ]
        bracket_match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", clean)
        if bracket_match:
            return bracket_match.group(1).strip()
        return clean

    async def evaluate(
        self,
        prediction: str,
        reference: str | None = None,
        context: str | None = None,
        schema: dict[str, Any] | None = None,
        required_fields: list[str] | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        effective_schema = schema or kwargs.get("json_schema")
        json_str = self.extract_json_str(prediction)

        # 1. Syntax Check
        try:
            parsed = json.loads(json_str)
        except Exception as exc:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="json_schema_validation",
                details={
                    "is_valid_json": False,
                    "error": f"Failed to parse JSON: {exc}",
                    "extracted_snippet": json_str[:150],
                },
            )

        # 2. Schema / Field Check
        req_fields = list(required_fields or [])
        if effective_schema and "required" in effective_schema and isinstance(effective_schema["required"], list):
            req_fields.extend(effective_schema["required"])
        req_fields = list(set(req_fields))

        missing_fields: list[str] = []
        type_errors: list[str] = []

        if isinstance(parsed, dict):
            for field in req_fields:
                if field not in parsed:
                    missing_fields.append(field)

            # Check property types, nested objects, arrays, and enums if schema specified
            if effective_schema and isinstance(effective_schema, dict):
                props = effective_schema.get("properties")
                if isinstance(props, dict):
                    for prop_name, prop_def in props.items():
                        if prop_name in parsed and isinstance(prop_def, dict):
                            self._validate_node(parsed[prop_name], prop_def, prop_name, missing_fields, type_errors)
        elif req_fields:
            missing_fields.extend(req_fields)

        has_schema_issues = bool(missing_fields or type_errors)
        passed = not has_schema_issues
        score = (
            1.0 if passed else 0.5
        )  # Valid JSON gets partial credit, full schema compliance gets 1.0

        return MetricResult(
            name=self.name,
            score=score,
            passed=passed,
            method="json_schema_validation",
            details={
                "is_valid_json": True,
                "missing_fields": missing_fields,
                "type_errors": type_errors,
                "parsed_keys": list(parsed.keys()) if isinstance(parsed, dict) else [],
            },
        )

"""Separate error-free RPC completion from physical execution."""
_FIELDS = frozenset({"success", "error", "errors", "code", "error_code", "errorCode",
                     "status", "status_code", "statusCode", "result", "data",
                     "message", "reason", "accepted", "ok", "isSuccess", "value"})
_SAFE_TOKENS = frozenset({"ok", "success", "accepted", "failed", "error", "denied",
                          "rejected", "pending", "queued", "forbidden", "not_allowed",
                          "not_supported", "unsupported", "timeout", "unknown", "completed",
                          "true", "false"})

def safe_shape(value, depth=0, field=None):
    """Fixed keys, limited depth; never include arbitrary strings or identifiers."""
    kind = {str: "string", bool: "boolean", int: "integer", float: "number",
            list: "array", dict: "object", type(None): "null"}.get(type(value), "other")
    shape = {"type": kind}
    if type(value) is bool:
        shape["value"] = value
    elif type(value) is int and field in {"code", "error_code", "errorCode", "status",
                                           "status_code", "statusCode"} and -99999 <= value <= 99999:
        shape["value"] = value
    elif isinstance(value, str) and value.lower() in _SAFE_TOKENS:
        shape["value"] = value.lower()
    elif depth < 3 and isinstance(value, dict):
        shape["fields"] = {key: safe_shape(value[key], depth + 1, key)
                           for key in sorted(_FIELDS & value.keys())}
        unknown = set(value) - _FIELDS
        if unknown:
            shape["other_field_count"] = len(unknown)
            shape["other_field_types"] = sorted({
                safe_shape(value[key], 3)["type"] for key in list(unknown)[:32]
            })
    elif depth < 3 and isinstance(value, list):
        shape["length"] = len(value)
        shape["items"] = [safe_shape(item, depth + 1) for item in value[:3]]
    return shape

def completion_outcome(result, error):
    rejected = bool(error) or result is False or (
        isinstance(result, dict) and (bool(result.get("error")) or result.get("success") is False)
    )
    accepted = not rejected and (result is True or (
        isinstance(result, dict) and result.get("success") is True
    ))
    # "success=false" or free-text errors can still mean an unknown delivery
    # outcome. A repeatable manual action only rearms on a typed negative.
    typed_rejection = not error and (result is False or (
        rejected and isinstance(result, dict)
        and isinstance(result.get("status"), str)
        and result["status"].lower() in {"denied", "rejected", "forbidden", "not_allowed", "unsupported"}
    ))
    shape = safe_shape(result)
    return {"typed_rejection": typed_rejection, "acknowledged": not rejected, "success": accepted, "rejected": rejected,
            "result_type": shape["type"], "response_shape": shape}

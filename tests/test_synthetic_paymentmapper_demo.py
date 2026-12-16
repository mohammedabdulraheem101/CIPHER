"""Synthetic-only payment mapping demonstration; not application or production code."""

SIMULATION_LABEL = "SYNTHETIC SIMULATION — NOT PRODUCTION VERIFICATION"


def _synthetic_safe_payment_mapping(payload: dict[str, object]) -> dict[str, object]:
    """Model a controlled mapping result for synthetic demo inputs only."""
    payment_method = payload.get("paymentMethod")
    if not isinstance(payment_method, str) or not payment_method.strip():
        return {
            "simulation_label": SIMULATION_LABEL,
            "status": "validation_error",
            "code": "payment_method_missing",
            "message": "Synthetic payload is missing the required paymentMethod.",
        }

    return {
        "simulation_label": SIMULATION_LABEL,
        "status": "mapped",
        "payment_method": payment_method,
    }


def test_synthetic_simulation_maps_valid_payment_method():
    """SYNTHETIC SIMULATION — NOT PRODUCTION VERIFICATION."""
    result = _synthetic_safe_payment_mapping({
        "synthetic": True,
        "paymentMethod": "test-card",
    })

    assert result == {
        "simulation_label": SIMULATION_LABEL,
        "status": "mapped",
        "payment_method": "test-card",
    }
    print(f"{SIMULATION_LABEL}: valid synthetic payload mapped")


def test_synthetic_simulation_rejects_missing_payment_method_safely():
    """SYNTHETIC SIMULATION — NOT PRODUCTION VERIFICATION."""
    result = _synthetic_safe_payment_mapping({
        "synthetic": True,
        "provider_response": "test-fixture",
    })

    assert result == {
        "simulation_label": SIMULATION_LABEL,
        "status": "validation_error",
        "code": "payment_method_missing",
        "message": "Synthetic payload is missing the required paymentMethod.",
    }
    print(f"{SIMULATION_LABEL}: missing field returned controlled validation")

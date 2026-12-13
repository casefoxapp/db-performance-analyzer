# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Deployment-specific behaviour: the first-run setup code and AWS Marketplace entitlement.

Standard installs need neither. AWS Marketplace images must not let whoever reaches a new
instance first take it over, so setup asks for a code only the owner can see: the EC2 instance
ID (AMI product) or a code printed in the container log (container product). Paid container
products also call AWS Marketplace RegisterUsage once at start-up; if the customer isn't
subscribed the app stays locked, as AWS requires."""
import logging
import secrets
import urllib.request

from .config import DATA_DIR, DEPLOYMENT, SETUP_CODE, REQUIRE_SETUP_CODE, AWS_PRODUCT_CODE, AWS_PUBLIC_KEY_VERSION

log = logging.getLogger("dpa.marketplace")
_IMDS = "http://169.254.169.254/latest"
state = {"entitled": True, "entitlement_error": None, "metering": None}


def instance_id(timeout=2):
    """EC2 instance ID through IMDSv2, or None when not on EC2."""
    try:
        req = urllib.request.Request(_IMDS + "/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "300"})
        token = urllib.request.urlopen(req, timeout=timeout).read().decode()
        req = urllib.request.Request(_IMDS + "/meta-data/instance-id", headers={"X-aws-ec2-metadata-token": token})
        return urllib.request.urlopen(req, timeout=timeout).read().decode().strip()
    except Exception:
        return None


_cached = {}


def setup_code():
    """(code, hint) the first administrator must enter, or (None, None) when not required."""
    if "v" in _cached:
        return _cached["v"]
    result = (None, None)
    if SETUP_CODE:
        result = (SETUP_CODE, "the setup code your administrator configured (APP_SETUP_CODE)")
    elif DEPLOYMENT == "aws-ami":
        iid = instance_id()
        if iid:
            result = (iid, "this server's EC2 instance ID (i-...), shown in the AWS EC2 console")
        else:
            result = (_file_code(), "the setup code printed in the application log")
    elif REQUIRE_SETUP_CODE:
        result = (_file_code(), "the setup code printed in the application log "
                                "(docker logs dpa, or the container's log in ECS / CloudWatch)")
    _cached["v"] = result
    return result


def _file_code():
    f = DATA_DIR / "setup-code.txt"
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    code = "-".join(secrets.token_hex(3) for _ in range(3))
    f.write_text(code, encoding="utf-8")
    return code


def announce_setup_code(setup_required):
    code, hint = setup_code()
    if code and setup_required:
        if DEPLOYMENT == "aws-ami" and code.startswith("i-"):
            log.warning("First-time setup: enter this server's EC2 instance ID as the setup code.")
        else:
            log.warning("First-time setup code: %s", code)


def register_usage():
    """AWS Marketplace RegisterUsage for paid container products. No-op unless a product code is set."""
    if not AWS_PRODUCT_CODE:
        return
    try:
        import boto3  # only installed in the AWS image
        nonce = secrets.token_hex(16)
        r = boto3.client("meteringmarketplace").register_usage(
            ProductCode=AWS_PRODUCT_CODE, PublicKeyVersion=AWS_PUBLIC_KEY_VERSION, Nonce=nonce)
        state["metering"] = {"registered": True, "signature_present": bool(r.get("Signature"))}
        log.info("AWS Marketplace usage registered for product %s", AWS_PRODUCT_CODE)
    except Exception as e:
        name = type(e).__name__
        code = getattr(e, "response", {}).get("Error", {}).get("Code", name) if hasattr(e, "response") else name
        state["entitled"] = False
        state["entitlement_error"] = (
            "This copy was launched from AWS Marketplace but the AWS account isn't subscribed to it, or the task "
            f"role lacks aws-marketplace:RegisterUsage ({code}). Subscribe in AWS Marketplace and check the IAM role.")
        log.error("AWS Marketplace RegisterUsage failed: %s: %s", code, e)


def info():
    return {"deployment": DEPLOYMENT, "entitled": state["entitled"], "entitlement_error": state["entitlement_error"],
            "metered": bool(AWS_PRODUCT_CODE)}


def check_code(given):
    code, _ = setup_code()
    if not code:
        return True
    return secrets.compare_digest((given or "").strip(), code)

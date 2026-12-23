"""DigitalOcean wording and withholding rules for the generated tools (see generated.py)."""
import json
import re

UNTESTED = True

# Page size and page parameters of the list calls, used to say how to read the next page of a cut answer.
PAGING_PARAMS = (
    ("per_page", "page"),
    ("pagination_per_page", "pagination_page"),
    ("page_size", "page_token"),
    ("limit", "after"),
)

# Never returned by a normal tool (nested at any depth). The generic name rules in generated.py already cover most
# password / token / key names; these add the fields they miss: signed or presigned links, one-time login links,
# Slack / webhook destinations (their URL is the secret) and the key objects of the partner network.
DROP_FIELDS = (
    "password", "passwd", "secret_key", "api_key", "api_token", "access_token", "refresh_token", "bearer_token", "hf_token",
    "webhook_secret", "private_key", "client_secret", "client_key_data", "client_certificate_data",
    "registry_credential", "registry_credentials", "service_key", "bgp_auth_key",
    "output_file_url", "error_file_url", "sso_url", "oauth_authorize_url", "repo_clone_url",
    "upload_url", "presigned_url", "download_url", "signed_url", "part_urls", "trajectory_url",
    "connect_url", "poll_url", "verification_code", "authorization_url",
    "slack", "slack_webhooks", "webhook",
)
DROP_PATTERN = r"password|passwd|secret_key|private_key|client_secret|api_key$|access_token|refresh_token|bearer_token|webhook_secret|hf_token"

_URL_LINKS = "The link is a bearer secret for a short time; do not share it."
_API_KEY = "The key can be used to call the model and agent endpoints; store it safely."
_TOKEN = "Anyone holding the token has the access it grants; store it safely."

# Tools whose answer is a password / secret in plain text on purpose (the value says what comes back).
SECRET_TOOLS = {
    # kubernetes / registry / databases / networking credentials
    "digitalocean_kubernetes_get_kubeconfig_1230cb": "Returns the cluster kubeconfig, including its client credentials. Anyone holding it can administer the cluster.",
    "digitalocean_kubernetes_get_credentials_c1c9ed": "Returns the cluster API token, client key and certificates. Anyone holding them can administer the cluster.",
    "digitalocean_registry_get_docker_credentials": "Returns a Docker config.json with the registry login (the auth value is a bearer secret).",
    "digitalocean_registries_get_docker_credentials": "Returns a Docker config.json with the registry login (the auth value is a bearer secret).",
    "digitalocean_vector_databases_get_credentials": "Returns the API token and user id of the vector database.",
    "digitalocean_partner_attachments_get_service_key": "Returns the service key of the partner attachment.",
    "digitalocean_partner_attachments_get_bgp_auth_key": "Returns the BGP authentication key of the partner attachment.",
    "digitalocean_partner_attachments_create_service_key": "Creates and returns a new service key of the partner attachment.",
    # access tokens
    "digitalocean_dedicated_inferences_list_tokens": "Returns the access tokens of the dedicated inference. " + _TOKEN,
    "digitalocean_dedicated_inferences_create_tokens": "Creates and returns a new access token. " + _TOKEN,
    "digitalocean_dedicated_inferences_create": "Creates the dedicated inference and returns its first access token. " + _TOKEN,
    "digitalocean_microvm_access_tokens_create": "Creates and returns a new MicroVM access token. " + _TOKEN,
    "digitalocean_genai_create_oauth2_dropbox_tokens": "Returns the Dropbox access and refresh tokens. " + _TOKEN,
    # model and agent API keys
    "digitalocean_genai_list_agent_api_keys": "Returns the agent API keys with their secret_key. " + _API_KEY,
    "digitalocean_genai_create_agent_api_key": "Creates and returns an agent API key with its secret_key. " + _API_KEY,
    "digitalocean_genai_update_agent_api_key": "Returns the agent API key with its secret_key. " + _API_KEY,
    "digitalocean_genai_regenerate_agent_api_key": "Replaces the agent API key and returns the new secret_key; the old one stops working. " + _API_KEY,
    "digitalocean_genai_list_model_api_keys": "Returns the model API keys with their secret_key. " + _API_KEY,
    "digitalocean_genai_update_model_api_key": "Returns the model API key with its secret_key. " + _API_KEY,
    "digitalocean_genai_regenerate_model_api_key": "Replaces the model API key and returns the new secret_key; the old one stops working. " + _API_KEY,
    # secrets store, webhooks, login links
    "digitalocean_security_get_secret": "Returns the stored values of the named secret.",
    "digitalocean_harness_create_trigger": "Creates the trigger and returns its webhook secret, which is shown only once.",
    "digitalocean_harness_post_trigger_rotate_secret": "Replaces the trigger's webhook secret and returns the new one, shown only once; the old one stops working.",
    "digitalocean_harness_create_provider_connect": "Returns the connect link, poll link and verification code of a provider login. " + _URL_LINKS,
    "digitalocean_harness_create_provider_connection": "Returns the provider connection with its connect link and verification code. " + _URL_LINKS,
    "digitalocean_harness_get_provider_connection": "Returns the provider connection with its connect link and verification code, if a login is pending. " + _URL_LINKS,
    "digitalocean_harness_post_provider_connection_reconnect": "Returns the provider connection with its connect link and verification code. " + _URL_LINKS,
    "digitalocean_connections_create": "Returns the connection with its authorization link, connect link and verification code. " + _URL_LINKS,
    "digitalocean_connections_get": "Returns the connection with its authorization link, connect link and verification code, if one is pending. " + _URL_LINKS,
    "digitalocean_connections_restart": "Returns the connection with its authorization link, connect link and verification code. " + _URL_LINKS,
    "digitalocean_connections_run_authorization_start": "Returns the authorization link, connect link and verification code. " + _URL_LINKS,
    "digitalocean_mcp_servers_run_resync": "Returns the server with its authorization link, connect link and verification code, if one is needed. " + _URL_LINKS,
    # live access links
    "digitalocean_apps_get_exec": "Returns a console (exec) websocket URL that gives shell access to the component. " + _URL_LINKS,
    "digitalocean_apps_get_exec_active_deployment": "Returns a console (exec) websocket URL that gives shell access to the component. " + _URL_LINKS,
    "digitalocean_harness_get_session_ingress": "Returns the preview URL of a session port. " + _URL_LINKS,
    "digitalocean_sandboxes_get_ingress": "Returns the preview URL of a sandbox port. " + _URL_LINKS,
    # log links (live and historic log URLs are signed)
    "digitalocean_apps_get_logs_active_deployment": "Returns signed live and historic log URLs. " + _URL_LINKS,
    "digitalocean_apps_get_logs_89f9a5": "Returns signed live and historic log URLs. " + _URL_LINKS,
    "digitalocean_apps_get_logs_aggregate": "Returns signed live and historic log URLs. " + _URL_LINKS,
    "digitalocean_apps_get_logs_active_deployment_aggregate": "Returns signed live and historic log URLs. " + _URL_LINKS,
    "digitalocean_apps_get_job_invocation_logs": "Returns signed live and historic log URLs. " + _URL_LINKS,
    "digitalocean_apps_get_event_logs": "Returns signed live and historic log URLs. " + _URL_LINKS,
    # download and upload links
    "digitalocean_genai_get_evaluation_dataset_download_url": "Returns a presigned download URL. " + _URL_LINKS,
    "digitalocean_genai_get_indexing_job_details_signed_url": "Returns a signed download URL. " + _URL_LINKS,
    "digitalocean_genai_get_model_evaluation_run_results_download_url": "Returns a presigned download URL. " + _URL_LINKS,
    "digitalocean_genai_get_scenario_set_download_url": "Returns a presigned download URL. " + _URL_LINKS,
    "digitalocean_genai_get_simulation_episode_trajectory_url": "Returns a presigned download URL. " + _URL_LINKS,
    "digitalocean_signals_get_export_download": "Returns a presigned export download URL. " + _URL_LINKS,
    "digitalocean_sandboxes_get_files_download": "Returns a presigned download URL of the staged file. " + _URL_LINKS,
    "digitalocean_harness_get_session_workspace_transfer": "Returns the transfer status and, when ready, a presigned download URL. " + _URL_LINKS,
    "digitalocean_genai_create_evaluation_dataset_file_upload_8bf574": "Returns presigned upload URLs. " + _URL_LINKS,
    "digitalocean_genai_create_data_source_file_upload_presigned_urls": "Returns presigned upload URLs. " + _URL_LINKS,
    "digitalocean_genai_create_model_eval_dataset_upload_pres_feb470": "Returns presigned upload URLs. " + _URL_LINKS,
    "digitalocean_genai_create_scenario_set_upload_presigned_urls": "Returns presigned upload URLs. " + _URL_LINKS,
    "digitalocean_sandboxes_post_files_upload": "Starts a staged upload and returns presigned upload URLs for its parts. " + _URL_LINKS,
    "digitalocean_sandboxes_post_files_upload_part_upload_urls": "Returns presigned upload URLs for more parts of a staged upload. " + _URL_LINKS,
    "digitalocean_harness_create_session_workspace_part_upload_urls": "Returns presigned upload URLs for parts of a workspace transfer. " + _URL_LINKS,
    "digitalocean_inference_create_batch_file": "Returns a presigned upload URL for the batch input file. " + _URL_LINKS,
}

_RECOVER = re.compile(r"restor|recover|soft[- ]delet|retain|undo|permanent|irrevers|cannot be (retrieved|deleted)|pending deletion", re.IGNORECASE)
_ACTION = re.compile(r"(?:^|_)(restart|cancel|pause|resume|rollback|revert|recycle|upgrade|reboot|resize|rotate|reconnect|regenerate|assign|attach|detach|enable|disable|"
                     r"start|stop|run|clear|resync|commit|retry|publish|promote|fork|snapshot|clone|duplicate)(?:_|$)", re.IGNORECASE)


_STAGED = {
    "digitalocean_insights_validate_log_export_destination_config": "Sends a test payload to the endpoint given; nothing is stored and no destination is created or changed.",
    "digitalocean_insights_validate_log_export_destination": "Sends a test payload to the stored endpoint of the destination; the destination and its delivery status are not changed.",
    "digitalocean_sandboxes_post_files_download": "Starts a staged export of the file out of the sandbox (a paused sandbox resumes); nothing in the sandbox is changed.",
}
# A POST that only creates a resource. Names and paths of actions, deletions, billing and model / command calls stay out.
_NOT_PLAIN = re.compile(r"restart|cancel|rollback|revert|rotate|regenerate|clear|reset|delete|deletion|destroy|update|action|command|promot|upgrade|"
                        r"fork|input|deposit|transfer|replace|exec|invoke|run|start|attach|assign|reconnect")


def is_plain_create(op) -> bool:
    name = op["name"]
    return (op["method"] == "POST" and bool(re.search(r"_create(_|$)", name)) and not _NOT_PLAIN.search(name)
            and "/billing/" not in op["path"] and not name.startswith("digitalocean_inference_")
            and name not in SECRET_TOOLS and not op["path"].rstrip("/").endswith(("/actions", "/test")))


def describe_effects(op) -> str:
    """What a change tool does to the account and whether it can be undone, in a few words, from method, name and summary."""
    name, method, cls, summary = op["name"], op["method"], op["cls"], op["summary"] or ""
    if name == "digitalocean_security_delete_secret":
        return "Schedules the secret for deletion; digitalocean_security_post_restore_secret restores it until it is purged."
    if name == "digitalocean_security_post_restore_secret":
        return "Cancels the scheduled deletion of the secret."
    if name in _STAGED:
        return _STAGED[name]
    if name in ADDITIVE:
        return "Only creates something new and does not delete or change existing data; sending it again creates another. Remove it with the matching delete tool if it was not wanted."
    if method == "GET":  # a GET that hands out access or starts something
        return "Does not change stored data but hands out access or starts an action; use it only when that is wanted."
    if method == "DELETE":
        if _RECOVER.search(summary):
            return "Deletes or deactivates the resource. Whether it can be restored is stated in the description above; do not assume it can."
        return "Deletes the resource. Not recoverable through this API unless the description above says otherwise."
    if method == "PUT":
        return "Replaces the resource with the body sent: fields left out may be reset or removed. The old values are not kept by this API."
    if method == "PATCH":
        return "Changes only the fields sent; the old values are not kept by this API."
    if re.search(r"_(create|add|import|upload|generate|mint)(_|$)", name) and not _ACTION.search(name):
        return "Creates something new; sending it again creates another. Remove it with the matching delete tool if it was not wanted."
    if _ACTION.search(name):
        return "Runs an action that changes the state of the resource (it may interrupt a running workload). It is not reversed by this API; check the current state first."
    return "Creates or changes data in the account. It is not reversed by this API; check the result before repeating it."


def _effects() -> dict[str, str]:
    from .generated_ops import OPS

    return {op["name"]: describe_effects(op) for op in OPS if op["cls"] in ("write", "high_risk")}


def _names(cond) -> frozenset:
    from .generated_ops import OPS

    return frozenset(op["name"] for op in OPS if op["cls"] in ("write", "high_risk") and cond(op))


# Annotation corrections. A POST that only creates something is additive, not destructive (is_plain_create; the generator
# class of these is write, so the high-risk wording about deleting data never applies to them); a POST that updates
# overwrites; calls that mint or replace a value give a different result each time they are sent.
ADDITIVE = _names(is_plain_create)
EFFECTS = _effects()

OVERWRITES = _names(lambda op: op["method"] == "POST" and re.search(r"_(update|replace|patch)(_|$)", op["name"]))
NOT_IDEMPOTENT = _names(lambda op: op["method"] in ("POST", "PUT", "PATCH")
                        and re.search(r"regenerate|rotate|create_tokens|create_secret|create_service_key|access_tokens_create", op["name"]))


def shape(op, kw, data):
    """Keep paging usable: the generic name rules would drop next_page_token (it contains "token"), so it is put back
    after the normal rendering. It is an opaque cursor, not a credential."""
    if op["name"] in SECRET_TOOLS or not isinstance(data, dict):
        return None
    token = data.get("next_page_token")
    if not isinstance(token, str) or not token or "page_token" not in {p["py"] for p in op["params"]}:
        return None
    from . import generated as G

    rest = {k: v for k, v in data.items() if k != "next_page_token"}
    out = json.loads(G.render(rest, frozenset(p["py"] for p in op["params"])))
    if not isinstance(out, dict):
        return None
    out["next_page_token"] = token
    out["next_page_note"] = "There is a next page: call again with page_token set to next_page_token."
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))

"""mitmproxy addon, loaded by mitmproxy itself (not imported by this package).

Without it mitmproxy holds back the whole LLM reply until it is done.
"""


def responseheaders(flow):
    if flow.response.headers.get("content-type", "").startswith("text/event-stream"):
        flow.response.stream = True

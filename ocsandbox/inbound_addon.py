"""mitmproxy addon: requests to an exposed port carry the Host header of that port.

In reverse mode mitmproxy replaces the Host header with the address of its
upstream, which is an internal port of the bridge. Servers that check Host or
Origin, such as development servers, would refuse the request or build wrong
addresses. This addon sets the header to 127.0.0.1 and the port you connected
to. The original header is gone before any addon runs, so a browser that
used "localhost" is changed to "127.0.0.1". The Origin header is not touched.
"""

import os

ENV_VARIABLE = "OC_INBOUND"  # the exposed ports, separated by commas


class KeepHost:
    def __init__(self, ports):
        self.ports = ports

    def requestheaders(self, flow):
        port = flow.client_conn.sockname[1]
        if port in self.ports:
            flow.request.headers["host"] = f"127.0.0.1:{port}"


# Empty when the launcher imports this file
addons = ([KeepHost({int(p) for p in os.environ[ENV_VARIABLE].split(",") if p})]
          if os.environ.get(ENV_VARIABLE) else [])

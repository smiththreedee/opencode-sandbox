"""mitmproxy addon: protect the mitmweb UI with a token chosen by the launcher.

The launcher then knows the token and does not have to find it in the log. It
is passed in the environment, because other users can read command lines.
"""

import os

ENV_VARIABLE = "OC_WEB_TOKEN"


def load(_loader):
    # Imported here: the launcher loads this file too, and may lack mitmproxy
    from mitmproxy import ctx

    token = os.environ.get(ENV_VARIABLE)
    # Old mitmweb versions have no login, and no option to set
    if token and "web_password" in ctx.options:
        ctx.options.update(web_password=token)

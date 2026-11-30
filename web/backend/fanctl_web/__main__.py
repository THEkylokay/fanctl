"""Point d'entrée du serveur : python -m fanctl_web"""
import logging
import os

import uvicorn


def main() -> None:
    logging.basicConfig(level=os.environ.get("FANCTL_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("fanctl_web.api:app", host=os.environ.get("FANCTL_HOST", "0.0.0.0"),
                port=int(os.environ.get("FANCTL_PORT", "8000")), access_log=False,
                proxy_headers=False, timeout_graceful_shutdown=10)


if __name__ == "__main__":
    main()

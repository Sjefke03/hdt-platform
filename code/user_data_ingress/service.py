import os
from shared.messaging import BaseService, produces


class UserDataIngressService(BaseService):
    SERVICE_NAME = "user_data_ingress"

    @produces("user.ingress.stream")
    def produce_user_ingress_stream(self):
        return {"message": "Produced to user.ingress.stream by user_data_ingress", "payload": {"status": "ok"}}

    def run(self):
        self._connect()
        # Passive — waits for external triggers (no automatic sending)
        while True:
            import time
            time.sleep(3600)


if __name__ == "__main__":
    host = os.environ.get("RABBITMQ_HOST", "localhost")
    user = os.environ.get("RABBITMQ_USER", "guest")
    password = os.environ.get("RABBITMQ_PASS", "guest")
    svc = UserDataIngressService(host=host, user=user, password=password)
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()

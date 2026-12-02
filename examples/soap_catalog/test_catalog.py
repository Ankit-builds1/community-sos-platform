from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
import threading
import unittest
from http.server import HTTPServer

from catalog import Catalog, get_title


class CatalogRoundTrip(unittest.TestCase):
    def test_response_and_soap_fault_over_http(self):
        with HTTPServer(("127.0.0.1", 0), Catalog) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/catalog"
                self.assertTrue(get_title("bleeding", url))
                with self.assertRaisesRegex(ValueError, "Unknown guide"):
                    get_title("missing-guide", url)
            finally:
                server.shutdown()
                thread.join()


class WireBuffer:
    """Run the same HTTP handler over buffered request and response bytes."""
    def __init__(self):
        self.request = bytearray()
        self.response = bytearray()

    def sendall(self, data):
        self.request.extend(data)

    def makefile(self, *args):
        server_socket = SimpleNamespace(
            makefile=lambda *args: BytesIO(self.request),
            sendall=self.response.extend,
        )
        Catalog(server_socket, ("127.0.0.1", 0), None)
        return BytesIO(self.response)

    def close(self):
        pass


class BufferedCatalogTest(unittest.TestCase):
    def test_client_and_service_exchange(self):
        def connect(connection):
            connection.sock = WireBuffer()

        with patch("http.client.HTTPConnection.connect", connect):
            self.assertTrue(get_title("bleeding"))
            with self.assertRaisesRegex(ValueError, "Unknown guide"):
                get_title("missing-guide")

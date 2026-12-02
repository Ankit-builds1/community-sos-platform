"""Local SOAP 1.1 exercise serving guide titles from the project's public catalog."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
GUIDES = HERE.parents[1] / "firstaid" / "knowledge"
SOAP = "{http://schemas.xmlsoap.org/soap/envelope/}"
ET.register_namespace("soap", SOAP[1:-1])
CAT = "{urn:community-sos:catalog}"
BINDING = "{http://schemas.xmlsoap.org/wsdl/soap/}"
CONTRACT = ET.parse(HERE / "catalog.wsdl")
ACTION = CONTRACT.find(f".//{BINDING}operation").attrib["soapAction"]
ADDRESS = CONTRACT.find(f".//{BINDING}address").attrib["location"]


def envelope(node):
    root = ET.Element(SOAP + "Envelope")
    ET.SubElement(root, SOAP + "Body").append(node)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class Catalog(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/catalog":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 4096:
                raise ValueError("Invalid request size")
            raw = self.rfile.read(length)
            if b"<!" in raw:
                raise ValueError("Unsupported XML declaration")
            request = ET.fromstring(raw)
            operation = request.find(f"{SOAP}Body/{CAT}GetGuideTitle")
            if (request.tag != SOAP + "Envelope" or operation is None
                    or self.headers.get("SOAPAction", "").strip('"') != ACTION):
                raise ValueError("Unknown operation")
            titles = {p.stem: p.read_text(encoding="utf-8").splitlines()[0].lstrip("# ")
                      for p in GUIDES.glob("*.md")}
            if operation.text not in titles:
                raise ValueError("Unknown guide")
            reply = ET.Element(CAT + "GetGuideTitleResponse")
            reply.text = titles[operation.text]
            status = 200
        except (ValueError, ET.ParseError) as exc:
            reply = ET.Element(SOAP + "Fault")
            ET.SubElement(reply, "faultcode").text = "soap:Client"
            ET.SubElement(reply, "faultstring").text = str(exc)
            status = 500
        data = envelope(reply)
        self.send_response(status)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def get_title(slug, address=ADDRESS):
    operation = ET.Element(CAT + "GetGuideTitle")
    operation.text = slug
    request = Request(address, data=envelope(operation), headers={
        "Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{ACTION}"'})
    try:
        with urlopen(request, timeout=5) as response:
            root = ET.fromstring(response.read())
    except HTTPError as exc:
        with exc:
            fault = ET.fromstring(exc.read()).findtext(f"{SOAP}Body/{SOAP}Fault/faultstring")
        if fault:
            raise ValueError(fault) from exc
        raise
    return root.findtext(f"{SOAP}Body/{CAT}GetGuideTitleResponse")


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Catalog) as server:
        server.serve_forever()

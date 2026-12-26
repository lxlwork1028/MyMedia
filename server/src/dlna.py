# -*- coding: utf-8 -*-
"""Pure-Python DLNA / UPnP AV MediaServer v1 (SSDP + ContentDirectory SOAP) for Kodi & TVs."""

from __future__ import annotations

import hashlib
import mimetypes
import socket
import struct
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from database import LibraryDB

SSDP_ADDR = "239.255.255.250"
SSDP_PORT = 1900

MIME_OVERRIDES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".ts": "video/mp2t",
    ".flv": "video/x-flv",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".rmvb": "application/vnd.rn-realmedia-vbr",
}


def get_lan_ipv4_list() -> list[str]:
    ips: list[str] = []
    seen: set[str] = set()
    try:
        # Primary default-route IP first
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                ips.append(ip)
                seen.add(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if ip not in seen and not ip.startswith(("127.", "169.254.", "198.18.", "198.19.")):
                ips.append(ip)
                seen.add(ip)
    except OSError:
        pass
    return ips


def _pick_best_ip_for(client_ip: str, lan_ips: list[str]) -> str:
    if not lan_ips:
        return "127.0.0.1"
    cparts = client_ip.split(".")
    if len(cparts) == 4:
        # Prefer same /24 subnet
        prefix3 = ".".join(cparts[:3]) + "."
        for ip in lan_ips:
            if ip.startswith(prefix3):
                return ip
        # Fallback same /16
        prefix2 = ".".join(cparts[:2]) + "."
        for ip in lan_ips:
            if ip.startswith(prefix2):
                return ip
    return lan_ips[0]


def make_udn(app_dir: Path) -> str:
    digest = hashlib.sha1(str(app_dir.resolve()).encode("utf-8")).hexdigest()
    return f"uuid:{digest[:8]}-{digest[8:12]}-4{digest[13:16]}-a{digest[17:20]}-{digest[20:32]}"


def _video_mime(path: str) -> str:
    ext = Path(path).suffix.lower()
    return MIME_OVERRIDES.get(ext) or mimetypes.guess_type(path)[0] or "video/mp4"


def _fmt_duration(minutes: int, duration_sec: float = 0.0) -> str:
    sec = int(duration_sec) if duration_sec > 0 else int(minutes) * 60
    if sec <= 0:
        return ""
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h}:{m:02d}:{s:02d}"


def build_device_xml(friendly_name: str, udn: str) -> bytes:
    name = xml_escape(friendly_name)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <specVersion>
    <major>1</major>
    <minor>0</minor>
  </specVersion>
  <device>
    <deviceType>urn:schemas-upnp-org:device:MediaServer:1</deviceType>
    <friendlyName>{name}</friendlyName>
    <manufacturer>MyMediaHub</manufacturer>
    <modelName>MyMedia DLNA Server</modelName>
    <modelNumber>1.0</modelNumber>
    <UDN>{udn}</UDN>
    <serviceList>
      <service>
        <serviceType>urn:schemas-upnp-org:service:ContentDirectory:1</serviceType>
        <serviceId>urn:upnp-org:serviceId:ContentDirectory</serviceId>
        <SCPDURL>/dlna/cds.xml</SCPDURL>
        <controlURL>/dlna/cds/control</controlURL>
        <eventSubURL>/dlna/cds/event</eventSubURL>
      </service>
      <service>
        <serviceType>urn:schemas-upnp-org:service:ConnectionManager:1</serviceType>
        <serviceId>urn:upnp-org:serviceId:ConnectionManager</serviceId>
        <SCPDURL>/dlna/cms.xml</SCPDURL>
        <controlURL>/dlna/cms/control</controlURL>
        <eventSubURL>/dlna/cms/event</eventSubURL>
      </service>
    </serviceList>
  </device>
</root>
""".encode("utf-8")


CDS_SCPD_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<scpd xmlns="urn:schemas-upnp-org:service-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <actionList>
    <action>
      <name>Browse</name>
      <argumentList>
        <argument><name>ObjectID</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_ObjectID</relatedStateVariable></argument>
        <argument><name>BrowseFlag</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_BrowseFlag</relatedStateVariable></argument>
        <argument><name>Filter</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Filter</relatedStateVariable></argument>
        <argument><name>StartingIndex</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Index</relatedStateVariable></argument>
        <argument><name>RequestedCount</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>SortCriteria</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_SortCriteria</relatedStateVariable></argument>
        <argument><name>Result</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Result</relatedStateVariable></argument>
        <argument><name>NumberReturned</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>TotalMatches</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>UpdateID</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_UpdateID</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>Search</name>
      <argumentList>
        <argument><name>ContainerID</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_ObjectID</relatedStateVariable></argument>
        <argument><name>SearchCriteria</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_SearchCriteria</relatedStateVariable></argument>
        <argument><name>Filter</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Filter</relatedStateVariable></argument>
        <argument><name>StartingIndex</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Index</relatedStateVariable></argument>
        <argument><name>RequestedCount</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>SortCriteria</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_SortCriteria</relatedStateVariable></argument>
        <argument><name>Result</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Result</relatedStateVariable></argument>
        <argument><name>NumberReturned</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>TotalMatches</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Count</relatedStateVariable></argument>
        <argument><name>UpdateID</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_UpdateID</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>GetSearchCapabilities</name>
      <argumentList>
        <argument><name>SearchCaps</name><direction>out</direction><relatedStateVariable>SearchCapabilities</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>GetSortCapabilities</name>
      <argumentList>
        <argument><name>SortCaps</name><direction>out</direction><relatedStateVariable>SortCapabilities</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>GetSystemUpdateID</name>
      <argumentList>
        <argument><name>Id</name><direction>out</direction><relatedStateVariable>SystemUpdateID</relatedStateVariable></argument>
      </argumentList>
    </action>
  </actionList>
  <serviceStateTable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_ObjectID</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_Result</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_SearchCriteria</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_BrowseFlag</name><dataType>string</dataType>
      <allowedValueList><allowedValue>BrowseMetadata</allowedValue><allowedValue>BrowseDirectChildren</allowedValue></allowedValueList>
    </stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_Filter</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_SortCriteria</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_Index</name><dataType>ui4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_Count</name><dataType>ui4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_UpdateID</name><dataType>ui4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>SearchCapabilities</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>SortCapabilities</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="yes"><name>SystemUpdateID</name><dataType>ui4</dataType></stateVariable>
  </serviceStateTable>
</scpd>
"""

CMS_SCPD_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<scpd xmlns="urn:schemas-upnp-org:service-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <actionList>
    <action>
      <name>GetProtocolInfo</name>
      <argumentList>
        <argument><name>Source</name><direction>out</direction><relatedStateVariable>SourceProtocolInfo</relatedStateVariable></argument>
        <argument><name>Sink</name><direction>out</direction><relatedStateVariable>SinkProtocolInfo</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>GetCurrentConnectionIDs</name>
      <argumentList>
        <argument><name>ConnectionIDs</name><direction>out</direction><relatedStateVariable>CurrentConnectionIDs</relatedStateVariable></argument>
      </argumentList>
    </action>
    <action>
      <name>GetCurrentConnectionInfo</name>
      <argumentList>
        <argument><name>ConnectionID</name><direction>in</direction><relatedStateVariable>A_ARG_TYPE_ConnectionID</relatedStateVariable></argument>
        <argument><name>RcsID</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_RcsID</relatedStateVariable></argument>
        <argument><name>AVTransportID</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_AVTransportID</relatedStateVariable></argument>
        <argument><name>ProtocolInfo</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_ProtocolInfo</relatedStateVariable></argument>
        <argument><name>PeerConnectionManager</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_ConnectionManager</relatedStateVariable></argument>
        <argument><name>PeerConnectionID</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_ConnectionID</relatedStateVariable></argument>
        <argument><name>Direction</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_Direction</relatedStateVariable></argument>
        <argument><name>Status</name><direction>out</direction><relatedStateVariable>A_ARG_TYPE_ConnectionStatus</relatedStateVariable></argument>
      </argumentList>
    </action>
  </actionList>
  <serviceStateTable>
    <stateVariable sendEvents="yes"><name>SourceProtocolInfo</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="yes"><name>SinkProtocolInfo</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="yes"><name>CurrentConnectionIDs</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_ConnectionID</name><dataType>i4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_RcsID</name><dataType>i4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_AVTransportID</name><dataType>i4</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_ProtocolInfo</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_ConnectionManager</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_Direction</name><dataType>string</dataType></stateVariable>
    <stateVariable sendEvents="no"><name>A_ARG_TYPE_ConnectionStatus</name><dataType>string</dataType></stateVariable>
  </serviceStateTable>
</scpd>
"""

PROTOCOL_INFO = ",".join([
    "http-get:*:video/mp4:*",
    "http-get:*:video/x-matroska:*",
    "http-get:*:video/x-msvideo:*",
    "http-get:*:video/x-ms-wmv:*",
    "http-get:*:video/quicktime:*",
    "http-get:*:video/webm:*",
    "http-get:*:video/mp2t:*",
    "http-get:*:text/srt:*",
    "http-get:*:text/vtt:*",
    "http-get:*:image/jpeg:*",
    "http-get:*:image/png:*",
])


def _container_xml(obj_id: str, parent_id: str, title: str, child_count: int = 0) -> str:
    return (
        f'<container id="{xml_escape(obj_id)}" parentID="{xml_escape(parent_id)}" restricted="1" searchable="1" childCount="{child_count}">'
        f"<dc:title>{xml_escape(title)}</dc:title>"
        f"<upnp:class>object.container.storageFolder</upnp:class>"
        f"</container>"
    )


def _movie_item_xml(m: dict, parent_id: str, base_url: str) -> str:
    mid = int(m["id"])
    code = str(m.get("code") or "").strip()
    title = str(m.get("title") or m.get("file_name") or "").strip()
    display = f"[{code}] {title}" if code and not title.upper().startswith(code.upper()) else (title or code)
    mime = _video_mime(m["file_path"])
    size = int(m.get("file_size") or 0)
    dur = _fmt_duration(int(m.get("runtime") or 0), float(m.get("duration_sec") or 0))
    dur_attr = f' duration="{dur}"' if dur else ""
    safe_vname = urllib.parse.quote(Path(m["file_path"]).name)
    stream_url = f"{base_url}/api/stream/{mid}/{safe_vname}"
    proto = f"http-get:*:{mime}:DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"

    extras = []
    sub_res = ""
    if m.get("has_subtitle"):
        sub_name = urllib.parse.quote(f"{m.get('info_key') or code or mid}.srt")
        sub_url = f"{base_url}/api/subtitle/{mid}/{sub_name}"
        extras.append(f'<sec:CaptionInfoEx sec:type="srt">{xml_escape(sub_url)}</sec:CaptionInfoEx>')
        extras.append(f'<sec:CaptionInfo sec:type="srt">{xml_escape(sub_url)}</sec:CaptionInfo>')
        sub_res = f'<res protocolInfo="http-get:*:text/srt:*">{xml_escape(sub_url)}</res>'
    if m.get("has_poster"):
        art_url = f"{base_url}/api/image/poster/{mid}"
        extras.append(f"<upnp:albumArtURI>{xml_escape(art_url)}</upnp:albumArtURI>")
    if m.get("release_date"):
        extras.append(f"<dc:date>{xml_escape(m['release_date'])}</dc:date>")
    if m.get("summary"):
        extras.append(f"<dc:description>{xml_escape(m['summary'][:400])}</dc:description>")
    if m.get("director"):
        extras.append(f"<upnp:director>{xml_escape(m['director'])}</upnp:director>")
    if m.get("maker"):
        extras.append(f"<upnp:publisher>{xml_escape(m['maker'])}</upnp:publisher>")
    for a in m.get("actors") or []:
        extras.append(f"<upnp:actor>{xml_escape(a['name'])}</upnp:actor>")
    for g in m.get("genres") or []:
        extras.append(f"<upnp:genre>{xml_escape(g)}</upnp:genre>")

    return (
        f'<item id="movie:{mid}" parentID="{xml_escape(parent_id)}" restricted="1">'
        f"<dc:title>{xml_escape(display)}</dc:title>"
        f"<upnp:class>object.item.videoItem.movie</upnp:class>"
        f"{''.join(extras)}"
        f'<res protocolInfo="{proto}" size="{size}"{dur_attr}>{xml_escape(stream_url)}</res>'
        f"{sub_res}"
        f"</item>"
    )


def _wrap_didl(entries: list[str]) -> str:
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
        'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/" '
        'xmlns:sec="http://www.sec.co.kr/">'
        + "".join(entries)
        + "</DIDL-Lite>"
    )


def _soap_envelope(action: str, service_type: str, inner_xml: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action}Response xmlns:u="{service_type}">'
        f"{inner_xml}"
        f"</u:{action}Response>"
        "</s:Body>"
        "</s:Envelope>"
    ).encode("utf-8")


def _parse_soap_args(body: bytes) -> tuple[str, dict[str, str]]:
    root = ET.fromstring(body)
    body_el = None
    for el in root.iter():
        if el.tag.endswith("Body"):
            body_el = el
            break
    if body_el is None or len(body_el) == 0:
        return "", {}
    action_el = list(body_el)[0]
    action_name = action_el.tag.split("}", 1)[-1]
    args = {}
    for child in action_el:
        args[child.tag.split("}", 1)[-1]] = (child.text or "").strip()
    return action_name, args


def handle_cds_soap(body: bytes, db: LibraryDB, base_url: str, friendly_name: str) -> bytes:
    action, args = _parse_soap_args(body)
    svc = "urn:schemas-upnp-org:service:ContentDirectory:1"
    upd = db.system_update_id

    if action == "GetSystemUpdateID":
        return _soap_envelope(action, svc, f"<Id>{upd}</Id>")
    if action == "GetSearchCapabilities":
        return _soap_envelope(action, svc, "<SearchCaps>dc:title,upnp:actor,upnp:genre</SearchCaps>")
    if action == "GetSortCapabilities":
        return _soap_envelope(action, svc, "<SortCaps>dc:title,dc:date</SortCaps>")

    if action == "Search":
        crit = args.get("SearchCriteria", "")
        q = ""
        if '"' in crit:
            parts = crit.split('"')
            if len(parts) >= 2:
                q = parts[1]
        start = int(args.get("StartingIndex") or 0)
        count = int(args.get("RequestedCount") or 0) or 100
        items, total = db.list_movies(q=q, offset=start, limit=count)
        xml_items = [_movie_item_xml(m, "0", base_url) for m in items]
        didl = xml_escape(_wrap_didl(xml_items))
        return _soap_envelope(
            action,
            svc,
            f"<Result>{didl}</Result><NumberReturned>{len(xml_items)}</NumberReturned><TotalMatches>{total}</TotalMatches><UpdateID>{upd}</UpdateID>",
        )

    # Default: Browse
    obj_id = args.get("ObjectID", "0") or "0"
    flag = args.get("BrowseFlag", "BrowseDirectChildren")
    start = int(args.get("StartingIndex") or 0)
    req_count = int(args.get("RequestedCount") or 0)
    limit = req_count if req_count > 0 else 500

    if flag == "BrowseMetadata":
        if obj_id.startswith("movie:"):
            mid = int(obj_id.split(":", 1)[1])
            m = db.get_movie(mid)
            entries = [_movie_item_xml(m, "all", base_url)] if m else []
        else:
            entries = [_container_xml(obj_id, "0", friendly_name if obj_id == "0" else obj_id, 1)]
        didl = xml_escape(_wrap_didl(entries))
        return _soap_envelope(
            "Browse",
            svc,
            f"<Result>{didl}</Result><NumberReturned>{len(entries)}</NumberReturned><TotalMatches>{len(entries)}</TotalMatches><UpdateID>{upd}</UpdateID>",
        )

    entries: list[str] = []
    total = 0

    if obj_id == "0":
        facets = db.list_facets()
        st = facets["stats"]
        children = [
            _container_xml("all", "0", "全部影片", st["total"]),
            _container_xml("recent", "0", "最近添加", min(st["total"], 50)),
            _container_xml("actors", "0", "按演员分类", st["actors"]),
            _container_xml("studios", "0", "按片商分类", len(facets["makers"])),
            _container_xml("series", "0", "按系列分类", len(facets["series"])),
            _container_xml("genres", "0", "按标签分类", len(facets["genres"])),
            _container_xml("dirs", "0", "按文件夹浏览", len(facets["dirs"])),
            _container_xml("unscraped", "0", "未刮削影片", st["unscraped"]),
        ]
        total = len(children)
        entries = children[start : start + limit]
    elif obj_id == "all":
        items, total = db.list_movies(sort="date_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "recent":
        items, total = db.list_movies(sort="added_desc", offset=start, limit=min(limit, 50))
        total = min(total, 50)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "unscraped":
        items, total = db.list_movies(filter_mode="unscraped", sort="added_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "actors":
        actors = db.list_actors(sort="count_desc")
        total = len(actors)
        for a in actors[start : start + limit]:
            entries.append(
                _container_xml(
                    f"actor:{urllib.parse.quote(a['name'], safe='')}",
                    "actors",
                    f"{a['name']} ({a['movie_count']})",
                    a["movie_count"],
                )
            )
    elif obj_id.startswith("actor:"):
        actor_name = urllib.parse.unquote(obj_id[6:])
        items, total = db.list_movies(actor=actor_name, sort="date_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "studios":
        makers = db.list_facets()["makers"]
        total = len(makers)
        for mk in makers[start : start + limit]:
            entries.append(
                _container_xml(
                    f"studio:{urllib.parse.quote(mk['name'], safe='')}",
                    "studios",
                    f"{mk['name']} ({mk['count']})",
                    mk["count"],
                )
            )
    elif obj_id.startswith("studio:"):
        maker_name = urllib.parse.unquote(obj_id[7:])
        items, total = db.list_movies(maker=maker_name, sort="date_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "series":
        ser = db.list_facets()["series"]
        total = len(ser)
        for s in ser[start : start + limit]:
            entries.append(
                _container_xml(
                    f"series:{urllib.parse.quote(s['name'], safe='')}",
                    "series",
                    f"{s['name']} ({s['count']})",
                    s["count"],
                )
            )
    elif obj_id.startswith("series:"):
        ser_name = urllib.parse.unquote(obj_id[7:])
        items, total = db.list_movies(series=ser_name, sort="date_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "genres":
        genres = db.list_facets()["genres"]
        total = len(genres)
        for g in genres[start : start + limit]:
            entries.append(
                _container_xml(
                    f"genre:{urllib.parse.quote(g['name'], safe='')}",
                    "genres",
                    f"{g['name']} ({g['count']})",
                    g["count"],
                )
            )
    elif obj_id.startswith("genre:"):
        genre_name = urllib.parse.unquote(obj_id[6:])
        items, total = db.list_movies(genre=genre_name, sort="date_desc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]
    elif obj_id == "dirs":
        dirs = db.list_facets()["dirs"]
        total = len(dirs)
        for d in dirs[start : start + limit]:
            entries.append(
                _container_xml(
                    f"dir:{urllib.parse.quote(d['name'], safe='')}",
                    "dirs",
                    f"{d['name']} ({d['count']})",
                    d["count"],
                )
            )
    elif obj_id.startswith("dir:"):
        dir_name = urllib.parse.unquote(obj_id[4:])
        items, total = db.list_movies(media_dir=dir_name, sort="code_asc", offset=start, limit=limit)
        entries = [_movie_item_xml(m, obj_id, base_url) for m in items]

    didl = xml_escape(_wrap_didl(entries))
    return _soap_envelope(
        "Browse",
        svc,
        f"<Result>{didl}</Result><NumberReturned>{len(entries)}</NumberReturned><TotalMatches>{total}</TotalMatches><UpdateID>{upd}</UpdateID>",
    )


def handle_cms_soap(body: bytes) -> bytes:
    action, _ = _parse_soap_args(body)
    svc = "urn:schemas-upnp-org:service:ConnectionManager:1"
    if action == "GetProtocolInfo":
        return _soap_envelope(action, svc, f"<Source>{PROTOCOL_INFO}</Source><Sink></Sink>")
    if action == "GetCurrentConnectionIDs":
        return _soap_envelope(action, svc, "<ConnectionIDs>0</ConnectionIDs>")
    return _soap_envelope(
        action or "GetCurrentConnectionInfo",
        svc,
        "<RcsID>0</RcsID><AVTransportID>0</AVTransportID><ProtocolInfo></ProtocolInfo>"
        "<PeerConnectionManager></PeerConnectionManager><PeerConnectionID>-1</PeerConnectionID>"
        "<Direction>Output</Direction><Status>OK</Status>",
    )


class SsdpBroadcaster:
    """Listens on SSDP multicast (239.255.255.250:1900) and announces MediaServer."""

    def __init__(self, udn: str, http_port: int) -> None:
        self.udn = udn
        self.http_port = http_port
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._listen_thread: threading.Thread | None = None
        self._notify_thread: threading.Thread | None = None

    def _service_types(self) -> list[tuple[str, str]]:
        return [
            ("upnp:rootdevice", f"{self.udn}::upnp:rootdevice"),
            (self.udn, self.udn),
            ("urn:schemas-upnp-org:device:MediaServer:1", f"{self.udn}::urn:schemas-upnp-org:device:MediaServer:1"),
            ("urn:schemas-upnp-org:service:ContentDirectory:1", f"{self.udn}::urn:schemas-upnp-org:service:ContentDirectory:1"),
            ("urn:schemas-upnp-org:service:ConnectionManager:1", f"{self.udn}::urn:schemas-upnp-org:service:ConnectionManager:1"),
        ]

    def start(self) -> bool:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", SSDP_PORT))
            sock.settimeout(1.0)
            # Join multicast group on all LAN interfaces
            lan_ips = get_lan_ipv4_list() or ["0.0.0.0"]
            for ip in lan_ips:
                try:
                    mreq = struct.pack("4s4s", socket.inet_aton(SSDP_ADDR), socket.inet_aton(ip))
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                except OSError:
                    pass
            self._sock = sock
        except OSError:
            return False

        self._stop_event.clear()
        self._listen_thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._listen_thread.start()
        self._notify_thread = threading.Thread(target=self._notify_loop, daemon=True)
        self._notify_thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._send_notify("ssdp:byebye")
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send_notify(self, nts: str) -> None:
        lan_ips = get_lan_ipv4_list()
        if not lan_ips:
            return
        for ip in lan_ips:
            loc = f"http://{ip}:{self.http_port}/dlna/device.xml"
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                for nt, usn in self._service_types():
                    msg = (
                        "NOTIFY * HTTP/1.1\r\n"
                        f"HOST: {SSDP_ADDR}:{SSDP_PORT}\r\n"
                        "CACHE-CONTROL: max-age=1800\r\n"
                        f"LOCATION: {loc}\r\n"
                        f"NT: {nt}\r\n"
                        f"NTS: {nts}\r\n"
                        "SERVER: Windows/10 UPnP/1.0 MyMedia/1.0\r\n"
                        f"USN: {usn}\r\n\r\n"
                    )
                    s.sendto(msg.encode("ascii"), (SSDP_ADDR, SSDP_PORT))
                s.close()
            except OSError:
                pass

    def _notify_loop(self) -> None:
        self._send_notify("ssdp:alive")
        while not self._stop_event.wait(120.0):
            self._send_notify("ssdp:alive")

    def _listen_loop(self) -> None:
        sock = self._sock
        if not sock:
            return
        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            text = data.decode("utf-8", errors="ignore")
            if not text.startswith("M-SEARCH"):
                continue
            st = ""
            for line in text.split("\r\n"):
                if line.upper().startswith("ST:"):
                    st = line.split(":", 1)[1].strip()
                    break
            if not st:
                continue
            lan_ips = get_lan_ipv4_list()
            best_ip = _pick_best_ip_for(addr[0], lan_ips)
            loc = f"http://{best_ip}:{self.http_port}/dlna/device.xml"
            date_hdr = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())

            for target_st, usn in self._service_types():
                if st in ("ssdp:all", target_st):
                    resp = (
                        "HTTP/1.1 200 OK\r\n"
                        "CACHE-CONTROL: max-age=1800\r\n"
                        f"DATE: {date_hdr}\r\n"
                        "EXT:\r\n"
                        f"LOCATION: {loc}\r\n"
                        "SERVER: Windows/10 UPnP/1.0 MyMedia/1.0\r\n"
                        f"ST: {target_st}\r\n"
                        f"USN: {usn}\r\n\r\n"
                    )
                    try:
                        sock.sendto(resp.encode("ascii"), addr)
                    except OSError:
                        pass

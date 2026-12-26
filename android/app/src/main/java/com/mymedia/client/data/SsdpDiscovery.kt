package com.mymedia.client.data

import android.content.Context
import android.net.wifi.WifiManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URI

/**
 * Discovers MyMedia servers on the local Wi-Fi via UPnP/DLNA SSDP M-SEARCH.
 */
object SsdpDiscovery {
    private const val SSDP_ADDR = "239.255.255.250"
    private const val SSDP_PORT = 1900

    suspend fun discoverMyMediaServers(
        context: Context,
        api: ApiClient,
        timeoutMs: Int = 2200,
    ): List<String> = withContext(Dispatchers.IO) {
        val foundBases = linkedSetOf<String>()
        var lock: WifiManager.MulticastLock? = null
        try {
            val wm = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
            lock = wm?.createMulticastLock("mymedia_ssdp")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (_: Exception) {
        }

        val query = (
            "M-SEARCH * HTTP/1.1\r\n" +
                "HOST: $SSDP_ADDR:$SSDP_PORT\r\n" +
                "MAN: \"ssdp:discover\"\r\n" +
                "MX: 1\r\n" +
                "ST: urn:schemas-upnp-org:device:MediaServer:1\r\n\r\n"
            ).toByteArray(Charsets.US_ASCII)

        var sock: DatagramSocket? = null
        try {
            sock = DatagramSocket()
            sock.soTimeout = 450
            val group = InetAddress.getByName(SSDP_ADDR)
            sock.send(DatagramPacket(query, query.size, group, SSDP_PORT))
            // Send twice for UDP reliability on Wi-Fi
            sock.send(DatagramPacket(query, query.size, group, SSDP_PORT))

            val buf = ByteArray(2048)
            val endAt = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < endAt) {
                try {
                    val pkt = DatagramPacket(buf, buf.size)
                    sock.receive(pkt)
                    val resp = String(pkt.data, 0, pkt.length, Charsets.UTF_8)
                    val locLine = resp.lines().firstOrNull {
                        it.trimStart().startsWith("LOCATION:", ignoreCase = true)
                    } ?: continue
                    val locUrl = locLine.substringAfter(":").trim()
                    val uri = try { URI(locUrl) } catch (_: Exception) { continue }
                    val scheme = uri.scheme ?: continue
                    val host = uri.host ?: continue
                    val port = if (uri.port > 0) ":${uri.port}" else ""
                    val base = "$scheme://$host$port"
                    if (foundBases.size < 8 && base !in foundBases) {
                        val isMyMedia = try {
                            api.probeMyMediaHealth(base)
                        } catch (_: Exception) {
                            false
                        }
                        if (isMyMedia) {
                            foundBases.add(base)
                        }
                    }
                } catch (_: SocketTimeoutException) {
                    continue
                } catch (_: Exception) {
                    break
                }
            }
        } catch (_: Exception) {
        } finally {
            try { sock?.close() } catch (_: Exception) {}
            try { lock?.release() } catch (_: Exception) {}
        }
        foundBases.toList()
    }
}

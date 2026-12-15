package ai.minimax.h3studio;

import android.content.Context;
import android.net.Uri;
import android.net.wifi.WifiManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Enumeration;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * Discovers MiniMax H3 Studio clients across local Wi-Fi/LAN and Tailscale networks,
 * verifies peering state (/api/v1/peering/discover), and performs 6-digit code pairing.
 */
public final class StudioDiscovery {
    public static final int DISCOVERY_UDP_PORT = 38194;
    public static final int[] DEFAULT_HTTP_PORTS = new int[]{38193, 8193};
    private static final String DISCOVERY_MAGIC = "minimax-h3-studio";

    private StudioDiscovery() {
    }

    public static final class PairedStudio {
        public final String deviceId;
        public final String machineName;
        public final String accessToken;
        public final List<String> addresses;

        public PairedStudio(String deviceId, String machineName, String accessToken, List<String> addresses) {
            this.deviceId = deviceId;
            this.machineName = machineName;
            this.accessToken = accessToken;
            this.addresses = Collections.unmodifiableList(new ArrayList<>(addresses));
        }

        public JSONObject toJson() throws Exception {
            JSONObject obj = new JSONObject();
            obj.put("device_id", deviceId);
            obj.put("machine_name", machineName);
            obj.put("access_token", accessToken);
            JSONArray arr = new JSONArray();
            for (String addr : addresses) {
                if (addr != null && !addr.isEmpty()) arr.put(addr);
            }
            obj.put("addresses", arr);
            return obj;
        }

        public static PairedStudio fromJson(JSONObject obj) {
            String id = obj.optString("device_id", "").trim();
            String name = obj.optString("machine_name", "H3 Studio").trim();
            String token = obj.optString("access_token", "").trim();
            List<String> urls = new ArrayList<>();
            JSONArray arr = obj.optJSONArray("addresses");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    String u = arr.optString(i, "").trim();
                    if (!u.isEmpty() && !urls.contains(u)) urls.add(u);
                }
            }
            if (id.isEmpty() || token.isEmpty()) return null;
            return new PairedStudio(id, name, token, urls);
        }
    }

    public static final class DiscoveredStudio {
        public final String deviceId;
        public final String machineName;
        public final String baseUrl;
        public final List<String> allAddresses;
        public final boolean sharingEnabled;
        public final boolean paired;
        public final String accessToken;
        public final boolean viaTailscale;

        public DiscoveredStudio(
                String deviceId,
                String machineName,
                String baseUrl,
                List<String> allAddresses,
                boolean sharingEnabled,
                boolean paired,
                String accessToken,
                boolean viaTailscale
        ) {
            this.deviceId = deviceId;
            this.machineName = machineName;
            this.baseUrl = baseUrl;
            this.allAddresses = Collections.unmodifiableList(new ArrayList<>(allAddresses));
            this.sharingEnabled = sharingEnabled;
            this.paired = paired;
            this.accessToken = accessToken;
            this.viaTailscale = viaTailscale;
        }
    }

    public static final class PairingResult {
        public final PairedStudio studio;
        public final String connectedUrl;
        public final String error;

        private PairingResult(PairedStudio studio, String connectedUrl, String error) {
            this.studio = studio;
            this.connectedUrl = connectedUrl;
            this.error = error;
        }

        public static PairingResult success(PairedStudio studio, String connectedUrl) {
            return new PairingResult(studio, connectedUrl, null);
        }

        public static PairingResult failure(String error) {
            return new PairingResult(null, null, error);
        }
    }

    public static boolean isTailscaleHost(String hostOrUrl) {
        if (hostOrUrl == null || hostOrUrl.isEmpty()) return false;
        String host = hostOrUrl;
        if (host.contains("://")) {
            Uri uri = Uri.parse(host);
            host = uri.getHost() != null ? uri.getHost() : "";
        }
        String[] parts = host.split("\\.");
        if (parts.length != 4) return false;
        try {
            int first = Integer.parseInt(parts[0]);
            int second = Integer.parseInt(parts[1]);
            return first == 100 && second >= 64 && second <= 127;
        } catch (NumberFormatException ignored) {
            return false;
        }
    }

    private static boolean isUsableLanIpv4(Inet4Address addr) {
        if (addr.isLoopbackAddress() || addr.isLinkLocalAddress() || addr.isMulticastAddress()) {
            return false;
        }
        byte[] raw = addr.getAddress();
        int b0 = raw[0] & 0xFF;
        int b1 = raw[1] & 0xFF;
        if (b0 == 10) return true;
        if (b0 == 172 && b1 >= 16 && b1 <= 31) return true;
        return b0 == 192 && b1 == 168;
    }

    /**
     * Probe a single base URL via GET /api/v1/peering/discover.
     */
    public static DiscoveredStudio probeEndpoint(
            String baseUrl,
            Map<String, PairedStudio> pairedByDevice,
            String explicitToken,
            int timeoutMs
    ) {
        DiscoveredStudio initial = probeOnce(baseUrl, explicitToken, timeoutMs);
        if (initial == null) return null;
        if (!initial.paired && explicitToken.isEmpty() && pairedByDevice != null) {
            PairedStudio saved = pairedByDevice.get(initial.deviceId);
            if (saved != null && !saved.accessToken.isEmpty()) {
                DiscoveredStudio authed = probeOnce(baseUrl, saved.accessToken, timeoutMs);
                if (authed != null) return authed;
            }
        }
        return initial;
    }

    private static DiscoveredStudio probeOnce(String baseUrl, String bearerToken, int timeoutMs) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(baseUrl + "/api/v1/peering/discover").openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setInstanceFollowRedirects(false);
            if (bearerToken != null && !bearerToken.isEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer " + bearerToken);
                conn.setRequestProperty("X-H3-Peer-Token", bearerToken);
            }
            int code = conn.getResponseCode();
            if (code != HttpURLConnection.HTTP_OK) return null;
            JSONObject json = new JSONObject(readStream(conn.getInputStream()));
            if (!DISCOVERY_MAGIC.equals(json.optString("service", ""))) return null;
            String deviceId = json.optString("device_id", "").trim();
            if (deviceId.isEmpty()) return null;
            String machineName = json.optString("machine_name", "H3 Studio").trim();
            boolean sharingEnabled = json.optBoolean("sharing_enabled", false);
            boolean paired = sharingEnabled && json.optBoolean("paired", false);
            Set<String> urls = new LinkedHashSet<>();
            urls.add(baseUrl);
            JSONArray addrArr = json.optJSONArray("addresses");
            if (addrArr != null) {
                for (int i = 0; i < addrArr.length(); i++) {
                    String u = addrArr.optString(i, "").trim();
                    if (!u.isEmpty()) urls.add(u);
                }
            }
            return new DiscoveredStudio(
                    deviceId,
                    machineName,
                    baseUrl,
                    new ArrayList<>(urls),
                    sharingEnabled,
                    paired,
                    paired ? (bearerToken != null ? bearerToken : "") : "",
                    isTailscaleHost(baseUrl)
            );
        } catch (Exception ignored) {
            return null;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    /**
     * Scan LAN & Tailscale for MiniMax H3 Studio instances.
     * Step 1: Fast-probe saved paired Studios (both LAN and Tailscale URLs) so already-paired
     *         Studios reconnect in < 1 second even across Tailscale subnets.
     * Step 2: UDP broadcast / Tailscale unicast beacon discovery + active Wi-Fi /24 HTTP sweep.
     */
    public static List<DiscoveredStudio> scanNetwork(
            Context context,
            Map<String, PairedStudio> pairedByDevice,
            String lastServerUrl
    ) {
        Map<String, DiscoveredStudio> foundByDevice = new LinkedHashMap<>();

        // 1. Fast probe known paired Studio URLs (covers Tailscale 100.x.y.z & saved LAN URLs)
        Map<String, String> priorityUrlTokens = new LinkedHashMap<>();
        if (pairedByDevice != null) {
            for (PairedStudio studio : pairedByDevice.values()) {
                for (String addr : studio.addresses) {
                    if (addr != null && !addr.isEmpty() && !priorityUrlTokens.containsKey(addr)) {
                        priorityUrlTokens.put(addr, studio.accessToken);
                    }
                }
            }
        }
        if (lastServerUrl != null && !lastServerUrl.isEmpty() && !priorityUrlTokens.containsKey(lastServerUrl)) {
            priorityUrlTokens.put(lastServerUrl, "");
        }

        if (!priorityUrlTokens.isEmpty()) {
            ExecutorService fastPool = Executors.newFixedThreadPool(Math.min(12, priorityUrlTokens.size()));
            List<Future<DiscoveredStudio>> fastFutures = new ArrayList<>();
            for (Map.Entry<String, String> entry : priorityUrlTokens.entrySet()) {
                final String url = entry.getKey();
                final String tok = entry.getValue();
                fastFutures.add(fastPool.submit(() -> probeEndpoint(url, pairedByDevice, tok, 1100)));
            }
            fastPool.shutdown();
            for (Future<DiscoveredStudio> future : fastFutures) {
                try {
                    DiscoveredStudio studio = future.get(1500, TimeUnit.MILLISECONDS);
                    mergeDiscovered(foundByDevice, studio);
                } catch (Exception ignored) {
                }
            }
        }

        // 2. UDP discovery (LAN broadcast + Tailscale unicast beacon listener)
        Set<String> candidateUrls = new LinkedHashSet<>(discoverViaUdp(context, 900));

        // 3. Enumerate active LAN /24 subnets for HTTP fallback sweep (handles APs blocking UDP broadcast)
        List<String> localSubnets = activeLanSubnets();
        for (String subnetPrefix : localSubnets) {
            for (int host = 1; host <= 254; host++) {
                String ip = subnetPrefix + host;
                for (int port : DEFAULT_HTTP_PORTS) {
                    candidateUrls.add("http://" + ip + ":" + port);
                }
            }
        }
        candidateUrls.removeAll(priorityUrlTokens.keySet());

        if (!candidateUrls.isEmpty()) {
            ExecutorService sweepPool = Executors.newFixedThreadPool(36);
            List<Callable<DiscoveredStudio>> tasks = new ArrayList<>(candidateUrls.size());
            for (String candidateUrl : candidateUrls) {
                tasks.add(() -> probeEndpoint(candidateUrl, pairedByDevice, "", 550));
            }
            try {
                List<Future<DiscoveredStudio>> results = sweepPool.invokeAll(tasks, 4200, TimeUnit.MILLISECONDS);
                for (Future<DiscoveredStudio> future : results) {
                    if (future.isDone() && !future.isCancelled()) {
                        try {
                            mergeDiscovered(foundByDevice, future.get());
                        } catch (Exception ignored) {
                        }
                    }
                }
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            } finally {
                sweepPool.shutdownNow();
            }
        }

        List<DiscoveredStudio> ordered = new ArrayList<>(foundByDevice.values());
        Collections.sort(ordered, new Comparator<DiscoveredStudio>() {
            @Override
            public int compare(DiscoveredStudio a, DiscoveredStudio b) {
                if (a.paired != b.paired) return a.paired ? -1 : 1;
                if (a.sharingEnabled != b.sharingEnabled) return a.sharingEnabled ? -1 : 1;
                if (a.viaTailscale != b.viaTailscale) return a.viaTailscale ? 1 : -1;
                return a.machineName.compareToIgnoreCase(b.machineName);
            }
        });
        return ordered;
    }

    private static void mergeDiscovered(Map<String, DiscoveredStudio> map, DiscoveredStudio candidate) {
        if (candidate == null) return;
        DiscoveredStudio existing = map.get(candidate.deviceId);
        if (existing == null) {
            map.put(candidate.deviceId, candidate);
            return;
        }
        // Prefer paired over unpaired, and direct LAN over Tailscale when both are reachable
        boolean replace = (!existing.paired && candidate.paired)
                || (existing.paired == candidate.paired && existing.viaTailscale && !candidate.viaTailscale);
        Set<String> mergedUrls = new LinkedHashSet<>(replace ? candidate.allAddresses : existing.allAddresses);
        mergedUrls.addAll(existing.allAddresses);
        mergedUrls.addAll(candidate.allAddresses);
        DiscoveredStudio winner = replace ? candidate : existing;
        map.put(candidate.deviceId, new DiscoveredStudio(
                winner.deviceId,
                winner.machineName,
                winner.baseUrl,
                new ArrayList<>(mergedUrls),
                winner.sharingEnabled,
                winner.paired,
                winner.accessToken,
                winner.viaTailscale
        ));
    }

    private static Set<String> discoverViaUdp(Context context, int listenMs) {
        Set<String> urls = new LinkedHashSet<>();
        WifiManager.MulticastLock lock = null;
        DatagramSocket socket = null;
        try {
            WifiManager wifi = (WifiManager) context.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wifi != null) {
                lock = wifi.createMulticastLock("h3studio-udp-discovery");
                lock.setReferenceCounted(false);
                lock.acquire();
            }
            socket = new DatagramSocket(null);
            socket.setReuseAddress(true);
            socket.setBroadcast(true);
            socket.bind(new InetSocketAddress(DISCOVERY_UDP_PORT));
            socket.setSoTimeout(250);

            byte[] probe = ("{\"discover\":\"" + DISCOVERY_MAGIC + "\"}").getBytes(StandardCharsets.UTF_8);
            Set<InetAddress> broadcastTargets = new LinkedHashSet<>();
            broadcastTargets.add(InetAddress.getByName("255.255.255.255"));
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            while (interfaces != null && interfaces.hasMoreElements()) {
                NetworkInterface nif = interfaces.nextElement();
                if (!nif.isUp() || nif.isLoopback()) continue;
                for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                    if (ia.getBroadcast() != null) broadcastTargets.add(ia.getBroadcast());
                }
            }
            for (InetAddress target : broadcastTargets) {
                try {
                    socket.send(new DatagramPacket(probe, probe.length, target, DISCOVERY_UDP_PORT));
                } catch (Exception ignored) {
                }
            }

            long deadline = System.currentTimeMillis() + listenMs;
            byte[] buf = new byte[4096];
            while (System.currentTimeMillis() < deadline) {
                try {
                    DatagramPacket packet = new DatagramPacket(buf, buf.length);
                    socket.receive(packet);
                    String text = new String(packet.getData(), packet.getOffset(), packet.getLength(), StandardCharsets.UTF_8);
                    JSONObject msg = new JSONObject(text);
                    if (!DISCOVERY_MAGIC.equals(msg.optString("service", ""))) continue;
                    int port = msg.optInt("port", 38193);
                    String senderIp = packet.getAddress().getHostAddress();
                    if (senderIp != null && !senderIp.isEmpty()) {
                        urls.add("http://" + senderIp + ":" + port);
                    }
                    JSONArray arr = msg.optJSONArray("addresses");
                    if (arr != null) {
                        for (int i = 0; i < arr.length(); i++) {
                            String u = arr.optString(i, "").trim();
                            if (!u.isEmpty()) urls.add(u);
                        }
                    }
                } catch (Exception ignored) {
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (socket != null) socket.close();
            if (lock != null && lock.isHeld()) {
                try {
                    lock.release();
                } catch (Exception ignored) {
                }
            }
        }
        return urls;
    }

    private static List<String> activeLanSubnets() {
        List<String> subnets = new ArrayList<>();
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            while (interfaces != null && interfaces.hasMoreElements()) {
                NetworkInterface nif = interfaces.nextElement();
                if (!nif.isUp() || nif.isLoopback()) continue;
                String name = nif.getName() != null ? nif.getName().toLowerCase() : "";
                if (name.startsWith("rmnet") || name.startsWith("ccmni") || name.startsWith("pdp")) {
                    continue; // skip cellular interfaces
                }
                Enumeration<InetAddress> addrs = nif.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress addr = addrs.nextElement();
                    if (!(addr instanceof Inet4Address)) continue;
                    Inet4Address v4 = (Inet4Address) addr;
                    if (!isUsableLanIpv4(v4)) continue;
                    String ip = v4.getHostAddress();
                    int lastDot = ip != null ? ip.lastIndexOf('.') : -1;
                    if (lastDot > 0) {
                        String prefix = ip.substring(0, lastDot + 1);
                        if (!subnets.contains(prefix) && subnets.size() < 2) {
                            subnets.add(prefix);
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return subnets;
    }

    private static String tr(String zh, String en) {
        String lang = Locale.getDefault().getLanguage();
        return (lang != null && lang.toLowerCase(Locale.ROOT).startsWith("zh")) ? zh : en;
    }

    /**
     * Pair this Android device with a target Studio using the 6-digit pairing code.
     * Enforces that the target Studio has enabled multi-device peering (`sharing_enabled`).
     */
    public static PairingResult pairWithCode(
            String baseUrl,
            String clientDeviceId,
            String clientDeviceName,
            String pairingCode
    ) {
        DiscoveredStudio discovered = probeOnce(baseUrl, "", 3500);
        if (discovered == null) {
            return PairingResult.failure(tr(
                    "无法连接该客户端，请确认 MiniMax Studio 已启动且处于同一局域网或 Tailscale 网络。",
                    "Could not reach this client; confirm MiniMax Studio is running on the same LAN or Tailscale network."
            ));
        }
        if (!discovered.sharingEnabled) {
            return PairingResult.failure(tr(
                    "该客户端未开启「多端互联」，请先在客户端开启多端互联后再配对。",
                    "Device Sharing is disabled on this client; enable Device Sharing on the host first."
            ));
        }
        if (pairingCode == null || !pairingCode.matches("\\d{6}")) {
            return PairingResult.failure(tr(
                    "请输入客户端「多端互联」面板显示的 6 位数字配对码。",
                    "Enter the 6-digit pairing code shown in the client's Device Sharing panel."
            ));
        }

        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(baseUrl + "/api/v1/peering/pair-client").openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(5000);
            conn.setReadTimeout(5000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
            conn.setRequestProperty("Accept-Language", tr("zh-CN", "en-US,en;q=0.9"));

            JSONObject payload = new JSONObject();
            payload.put("device_id", clientDeviceId);
            payload.put("device_name", clientDeviceName);
            payload.put("code", pairingCode);
            payload.put("client_type", "android");
            byte[] bodyBytes = payload.toString().getBytes(StandardCharsets.UTF_8);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(bodyBytes);
            }

            int status = conn.getResponseCode();
            if (status >= 400) {
                String errText = readStream(conn.getErrorStream());
                String detail = tr("配对失败（HTTP " + status + "）", "Pairing failed (HTTP " + status + ")");
                try {
                    detail = new JSONObject(errText).optString("detail", detail);
                } catch (Exception ignored) {
                }
                return PairingResult.failure(detail);
            }

            JSONObject resp = new JSONObject(readStream(conn.getInputStream()));
            String studioId = resp.optString("device_id", "").trim();
            String studioName = resp.optString("machine_name", "H3 Studio").trim();
            String accessToken = resp.optString("access_token", "").trim();
            if (studioId.isEmpty() || accessToken.isEmpty()) {
                return PairingResult.failure(tr("客户端返回的配对凭证无效。", "Invalid pairing credentials returned by client."));
            }
            Set<String> urls = new LinkedHashSet<>();
            urls.add(baseUrl);
            JSONArray arr = resp.optJSONArray("addresses");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    String u = arr.optString(i, "").trim();
                    if (!u.isEmpty()) urls.add(u);
                }
            }
            PairedStudio paired = new PairedStudio(studioId, studioName, accessToken, new ArrayList<>(urls));
            return PairingResult.success(paired, baseUrl);
        } catch (Exception exc) {
            return PairingResult.failure(tr("配对请求失败：", "Pairing request failed: ") + exc.getMessage());
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static String readStream(InputStream stream) throws Exception {
        if (stream == null) return "";
        StringBuilder sb = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(stream, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) sb.append(line);
        }
        return sb.toString();
    }
}

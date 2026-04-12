import java.io.IOException;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import mage.cards.decks.DeckCardInfo;
import mage.cards.decks.DeckCardLists;
import mage.cards.repository.CardInfo;
import mage.cards.repository.CardRepository;
import mage.constants.MatchBufferTime;
import mage.constants.MatchTimeLimit;
import mage.game.match.MatchOptions;
import mage.interfaces.MageClient;
import mage.interfaces.MageServer;
import mage.interfaces.ServerState;
import mage.interfaces.callback.ClientCallback;
import mage.interfaces.callback.ClientCallbackMethod;
import mage.players.PlayerType;
import mage.remote.Connection;
import mage.remote.SessionImpl;
import mage.utils.MageVersion;
import mage.view.MatchView;
import mage.view.SeatView;
import mage.view.TableView;
import org.jboss.remoting.InvokerLocator;
import org.jboss.remoting.transporter.TransporterClient;

public class XMageAIBatchRunner {
    private static final Pattern QTY_PREFIX = Pattern.compile("^\\s*(\\d+)\\s*x?\\s+(.+?)\\s*$");
    private static final Pattern QTY_SUFFIX = Pattern.compile("^\\s*(.+?)\\s+x(\\d+)\\s*$", Pattern.CASE_INSENSITIVE);
    private static final Pattern PRINTING_SUFFIX = Pattern.compile("^\\s*(.+?)\\s+\\([A-Za-z0-9]+\\)\\s+[A-Za-z0-9]+\\s*$");
    private static final Pattern TRAILING_MARKER = Pattern.compile("\\s+\\*[A-Za-z]+\\*\\s*$");
    private static final Pattern RESULT_ENTRY = Pattern.compile("\\s*([^,\\[]+)\\s*\\[(\\d+)-(\\d+)\\]");
    private static final Map<String, String> CARD_ALIASES = new HashMap<>();

    static {
        CARD_ALIASES.put("Giants Ire", "Giant's Ire");
        CARD_ALIASES.put("Druids Deliverance", "Druid's Deliverance");
        CARD_ALIASES.put("Guttershipe", "Guttersnipe");
        CARD_ALIASES.put("Rekdos Shread-Freak", "Rakdos Shred-Freak");
    }

    private static final class HeadlessClient implements MageClient {
        private final MageVersion version = new MageVersion(XMageAIBatchRunner.class);

        @Override
        public MageVersion getVersion() {
            return version;
        }

        @Override
        public void connected(String message) {
            System.out.println("[client] connected: " + message);
        }

        @Override
        public void disconnected(boolean askToReconnect, boolean keepSessionActive) {
            System.out.println("[client] disconnected (askToReconnect=" + askToReconnect
                    + ", keepSessionActive=" + keepSessionActive + ")");
        }

        @Override
        public void showMessage(String message) {
            System.out.println("[client] message: " + message);
        }

        @Override
        public void showError(String error) {
            System.err.println("[client] error: " + error);
        }

        @Override
        public void onNewConnection() {
            System.out.println("[client] new connection");
        }

        @Override
        public void onCallback(ClientCallback callback) {
            if (callback == null || callback.getMethod() == null) {
                return;
            }
            ClientCallbackMethod method = callback.getMethod();
            if (method == ClientCallbackMethod.SHOW_USERMESSAGE
                    || method == ClientCallbackMethod.SERVER_MESSAGE
                    || method == ClientCallbackMethod.GAME_ERROR) {
                System.out.println("[client] callback " + method + ": " + callback.getInfo());
            }
        }
    }

    private static final class Config {
        String host = "127.0.0.1";
        int port = 17171;
        String username = "botmaster";
        String password = "password123";
        String deckAPath;
        String deckBPath;
        String deckAName = "infect";
        String deckBName = "populate";
        PlayerType playerTypeA = PlayerType.COMPUTER_MAD;
        PlayerType playerTypeB = PlayerType.COMPUTER_MAD;
        int aiProfileA = 1;
        int aiProfileB = 1;
        int games = 10;
        int winsNeeded = 1; // Best-of-1 by default.
        int timeoutSecPerGame = 300;
        String gameType = "Two Player Duel";
        String deckType = "Constructed - Freeform";
        String outputJson = "";
        String callbackHost = "";
    }

    private static void die(String msg) {
        System.err.println("ERROR: " + msg);
        System.exit(1);
    }

    private static PlayerType parsePlayerType(String raw) {
        String normalized = raw.trim().toLowerCase(Locale.ROOT).replace('_', '-');
        if ("mad".equals(normalized) || "computer-mad".equals(normalized)) {
            return PlayerType.COMPUTER_MAD;
        }
        if ("monte-carlo".equals(normalized)
                || "montecarlo".equals(normalized)
                || "mcts".equals(normalized)
                || "computer-monte-carlo".equals(normalized)) {
            return PlayerType.COMPUTER_MONTE_CARLO;
        }
        if ("draftbot".equals(normalized) || "computer-draftbot".equals(normalized)) {
            return PlayerType.COMPUTER_DRAFT_BOT;
        }
        die("Unsupported --player-type: " + raw + " (supported: mad, monte-carlo|mcts, draftbot)");
        return PlayerType.COMPUTER_MAD; // Unreachable.
    }

    private static Config parseArgs(String[] args) {
        Config cfg = new Config();
        for (int i = 0; i < args.length; i++) {
            String arg = args[i];
            if ("--host".equals(arg) && i + 1 < args.length) {
                cfg.host = args[++i];
            } else if ("--port".equals(arg) && i + 1 < args.length) {
                cfg.port = Integer.parseInt(args[++i]);
            } else if ("--username".equals(arg) && i + 1 < args.length) {
                cfg.username = args[++i];
            } else if ("--password".equals(arg) && i + 1 < args.length) {
                cfg.password = args[++i];
            } else if ("--deck-a".equals(arg) && i + 1 < args.length) {
                cfg.deckAPath = args[++i];
            } else if ("--deck-b".equals(arg) && i + 1 < args.length) {
                cfg.deckBPath = args[++i];
            } else if ("--deck-a-name".equals(arg) && i + 1 < args.length) {
                cfg.deckAName = args[++i];
            } else if ("--deck-b-name".equals(arg) && i + 1 < args.length) {
                cfg.deckBName = args[++i];
            } else if ("--player-type".equals(arg) && i + 1 < args.length) {
                PlayerType parsed = parsePlayerType(args[++i]);
                cfg.playerTypeA = parsed;
                cfg.playerTypeB = parsed;
            } else if ("--player-type-a".equals(arg) && i + 1 < args.length) {
                cfg.playerTypeA = parsePlayerType(args[++i]);
            } else if ("--player-type-b".equals(arg) && i + 1 < args.length) {
                cfg.playerTypeB = parsePlayerType(args[++i]);
            } else if ("--ai-profile".equals(arg) && i + 1 < args.length) {
                int parsed = Integer.parseInt(args[++i]);
                cfg.aiProfileA = parsed;
                cfg.aiProfileB = parsed;
            } else if ("--ai-profile-a".equals(arg) && i + 1 < args.length) {
                cfg.aiProfileA = Integer.parseInt(args[++i]);
            } else if ("--ai-profile-b".equals(arg) && i + 1 < args.length) {
                cfg.aiProfileB = Integer.parseInt(args[++i]);
            } else if ("--games".equals(arg) && i + 1 < args.length) {
                cfg.games = Integer.parseInt(args[++i]);
            } else if ("--wins-needed".equals(arg) && i + 1 < args.length) {
                cfg.winsNeeded = Integer.parseInt(args[++i]);
            } else if ("--timeout-sec".equals(arg) && i + 1 < args.length) {
                cfg.timeoutSecPerGame = Integer.parseInt(args[++i]);
            } else if ("--game-type".equals(arg) && i + 1 < args.length) {
                cfg.gameType = args[++i];
            } else if ("--deck-type".equals(arg) && i + 1 < args.length) {
                cfg.deckType = args[++i];
            } else if ("--out-json".equals(arg) && i + 1 < args.length) {
                cfg.outputJson = args[++i];
            } else if ("--callback-host".equals(arg) && i + 1 < args.length) {
                cfg.callbackHost = args[++i];
            } else if ("--help".equals(arg) || "-h".equals(arg)) {
                printUsage();
                System.exit(0);
            } else {
                die("Unknown or incomplete argument: " + arg);
            }
        }

        if (cfg.deckAPath == null || cfg.deckBPath == null) {
            die("Missing required args --deck-a and --deck-b");
        }
        if (cfg.games <= 0) {
            die("--games must be > 0");
        }
        if (cfg.winsNeeded <= 0) {
            die("--wins-needed must be > 0");
        }
        if (cfg.aiProfileA < 0 || cfg.aiProfileB < 0) {
            die("--ai-profile, --ai-profile-a, --ai-profile-b must be >= 0");
        }
        return cfg;
    }

    private static void printUsage() {
        System.out.println("Usage: XMageAIBatchRunner --deck-a <path> --deck-b <path> [options]");
        System.out.println("Options:");
        System.out.println("  --host <host>               default: 127.0.0.1");
        System.out.println("  --port <port>               default: 17171");
        System.out.println("  --username <name>           default: botmaster");
        System.out.println("  --password <password>       default: password123");
        System.out.println("  --deck-a-name <name>        default: infect");
        System.out.println("  --deck-b-name <name>        default: populate");
        System.out.println("  --player-type <name>        sets both AI seats (mad|monte-carlo|mcts|draftbot)");
        System.out.println("  --player-type-a <name>      default: mad");
        System.out.println("  --player-type-b <name>      default: mad");
        System.out.println("  --ai-profile <n>            sets both AI seats; default: 1");
        System.out.println("  --ai-profile-a <n>          default: 1");
        System.out.println("  --ai-profile-b <n>          default: 1");
        System.out.println("  --games <n>                 default: 10");
        System.out.println("  --wins-needed <n>           default: 1");
        System.out.println("  --timeout-sec <seconds>     default: 300");
        System.out.println("  --game-type <name>          default: Two Player Duel");
        System.out.println("  --deck-type <name>          default: Constructed - Freeform");
        System.out.println("  --out-json <path>           optional JSON summary output");
        System.out.println("  --callback-host <host>      optional callback server host override");
    }

    private static Field findField(Class<?> type, String name) throws NoSuchFieldException {
        Class<?> current = type;
        while (current != null) {
            try {
                Field field = current.getDeclaredField(name);
                field.setAccessible(true);
                return field;
            } catch (NoSuchFieldException ignored) {
                current = current.getSuperclass();
            }
        }
        throw new NoSuchFieldException(name);
    }

    private static Object getFieldValue(Object target, String name) throws ReflectiveOperationException {
        return findField(target.getClass(), name).get(target);
    }

    private static void setFieldValue(Object target, String name, Object value) throws ReflectiveOperationException {
        findField(target.getClass(), name).set(target, value);
    }

    @SuppressWarnings({"rawtypes", "unchecked"})
    private static Enum<?> sessionState(String name) throws ReflectiveOperationException {
        Class<?> raw = Class.forName("mage.remote.SessionImpl$SessionState");
        Class<? extends Enum> enumClass = (Class<? extends Enum>) raw.asSubclass(Enum.class);
        return Enum.valueOf(enumClass, name);
    }

    private static void connectLocalSession(SessionImpl session, HeadlessClient client, Connection conn, String callbackHost)
            throws Exception {
        setFieldValue(session, "connection", conn);
        setFieldValue(session, "canceled", false);
        setFieldValue(session, "sessionState", sessionState("CONNECTING"));

        InvokerLocator locator = new InvokerLocator(conn.getURI());

        Map<String, String> serverConfig = new HashMap<>();
        serverConfig.put("writeTimeout", String.valueOf(conn.getSocketWriteTimeout()));
        serverConfig.put("generalizeSocketException", "true");
        MageServer server = (MageServer) TransporterClient.createTransporterClient(
                locator.getLocatorURI(), MageServer.class, serverConfig
        );
        setFieldValue(session, "server", server);

        String sessionId = UUID.randomUUID().toString();
        setFieldValue(session, "sessionId", sessionId);
        setFieldValue(session, "sessionState", sessionState("CONNECTED"));
        client.onNewConnection();

        String restoreSessionId = (String) getFieldValue(session, "restoreSessionId");
        boolean connected = server.connectUser(
                conn.getUsername(),
                conn.getPassword(),
                sessionId,
                restoreSessionId,
                client.getVersion(),
                conn.getUserIdStr()
        );
        if (!connected) {
            throw new IllegalStateException("connectUser returned false");
        }

        ServerState serverState = server.getServerState();
        if (serverState == null) {
            throw new IllegalStateException("server returned null state");
        }
        setFieldValue(session, "serverState", serverState);

        if (client.getVersion().compareTo(serverState.getVersion()) != 0) {
            throw new IllegalStateException(
                    "version mismatch: client=" + client.getVersion() + " server=" + serverState.getVersion()
            );
        }

        if (!"Admin".equals(conn.getUsername())) {
            server.connectSetUserData(
                    conn.getUsername(),
                    sessionId,
                    conn.getUserData(),
                    client.getVersion().toString(),
                    conn.getUserIdStr()
            );
        }

        client.connected(conn.getUsername() + "@" + conn.getHost() + ":" + conn.getPort() + " ");
    }

    private static String normalizeCardName(String raw) {
        String cleaned = TRAILING_MARKER.matcher(raw.trim()).replaceFirst("").trim();
        Matcher suffix = PRINTING_SUFFIX.matcher(cleaned);
        if (suffix.matches()) {
            return suffix.group(1).trim();
        }
        return cleaned;
    }

    private static DeckCardLists importDeck(String path, String expectedName) throws IOException {
        DeckCardLists deck = new DeckCardLists();
        deck.setName(expectedName);
        List<DeckCardInfo> cards = new ArrayList<>();
        Map<String, CardInfo> cardInfoCache = new HashMap<>();

        for (String rawLine : Files.readAllLines(Paths.get(path), StandardCharsets.UTF_8)) {
            String line = rawLine.trim();
            if (line.isEmpty() || line.startsWith("#")) {
                continue;
            }

            int qty = 1;
            String card = line;

            Matcher m1 = QTY_PREFIX.matcher(line);
            Matcher m2 = QTY_SUFFIX.matcher(line);
            if (m1.matches()) {
                qty = Integer.parseInt(m1.group(1));
                card = m1.group(2);
            } else if (m2.matches()) {
                qty = Integer.parseInt(m2.group(2));
                card = m2.group(1);
            }
            card = normalizeCardName(card);
            card = CARD_ALIASES.getOrDefault(card, card);

            if (qty <= 0) {
                continue;
            }
            String cacheKey = card.toLowerCase(Locale.ROOT);
            CardInfo info = cardInfoCache.get(cacheKey);
            if (info == null) {
                info = CardRepository.instance.findPreferredCoreExpansionCard(card);
                if (info == null) {
                    info = CardRepository.instance.findCard(card);
                }
                if (info == null) {
                    die("Card not found in local XMage DB while importing deck: " + card + " (" + path + ")");
                }
                cardInfoCache.put(cacheKey, info);
            }
            cards.add(new DeckCardInfo(info.getName(), info.getCardNumber(), info.getSetCode(), qty));
        }

        if (cards.isEmpty()) {
            die("No cards parsed from deck file: " + path);
        }
        deck.setCards(cards);
        return deck;
    }

    private static MatchOptions buildOptions(Config cfg) {
        MatchOptions options = new MatchOptions(
                cfg.deckAName + "_vs_" + cfg.deckBName + "_ai",
                cfg.gameType,
                false
        );
        // Required: table seats are created from this list.
        // If it's empty (or human-only), computer-vs-computer joins fail.
        options.getPlayerTypes().clear();
        options.getPlayerTypes().add(cfg.playerTypeA);
        options.getPlayerTypes().add(cfg.playerTypeB);
        options.setDeckType(cfg.deckType);
        options.setWinsNeeded(cfg.winsNeeded);
        options.setMatchTimeLimit(MatchTimeLimit.NONE);
        options.setMatchBufferTime(MatchBufferTime.NONE);
        options.setSpectatorsAllowed(false);
        options.setRated(false);
        return options;
    }

    private static boolean waitForConnected(SessionImpl session, int timeoutSec) throws InterruptedException {
        long deadline = System.currentTimeMillis() + timeoutSec * 1000L;
        while (System.currentTimeMillis() < deadline) {
            if (session.isConnected()) {
                return true;
            }
            Thread.sleep(250);
        }
        return session.isConnected();
    }

    private static Optional<MatchView> waitForFinishedMatch(
            SessionImpl session,
            UUID roomId,
            UUID tableId,
            Set<UUID> existingMatchIds,
            int timeoutSec
    ) throws Exception {
        long deadline = System.currentTimeMillis() + timeoutSec * 1000L;
        while (System.currentTimeMillis() < deadline) {
            for (MatchView mv : session.getFinishedMatches(roomId)) {
                UUID matchId = mv.getMatchId();
                if (matchId == null) {
                    continue;
                }
                if (tableId.equals(mv.getTableId()) && !existingMatchIds.contains(matchId)) {
                    return Optional.of(mv);
                }
            }
            Thread.sleep(1000);
        }
        return Optional.empty();
    }

    private static String jsonEscape(String input) {
        return input.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    private static String compactJsonString(String prettyJson) {
        StringBuilder out = new StringBuilder();
        boolean inString = false;
        boolean escaped = false;
        for (int i = 0; i < prettyJson.length(); i++) {
            char ch = prettyJson.charAt(i);
            if (escaped) {
                out.append(ch);
                escaped = false;
                continue;
            }
            if (ch == '\\') {
                out.append(ch);
                escaped = true;
                continue;
            }
            if (ch == '"') {
                out.append(ch);
                inString = !inString;
                continue;
            }
            if (!inString && Character.isWhitespace(ch)) {
                continue;
            }
            out.append(ch);
        }
        return out.toString();
    }

    private static String seatSummary(TableView table) {
        if (table == null || table.getSeats() == null || table.getSeats().isEmpty()) {
            return "<no seats>";
        }
        StringBuilder sb = new StringBuilder();
        List<SeatView> seats = table.getSeats();
        for (int i = 0; i < seats.size(); i++) {
            SeatView seat = seats.get(i);
            if (i > 0) {
                sb.append(" | ");
            }
            sb.append(i)
                    .append(":")
                    .append(seat.getPlayerType())
                    .append(":")
                    .append(seat.getPlayerName() == null ? "-" : seat.getPlayerName());
        }
        return sb.toString();
    }

    private static String detectWinnerName(String result) {
        String normalizedResult = result == null ? "" : result.trim();
        if (normalizedResult.isEmpty()) {
            return "";
        }

        Matcher matcher = RESULT_ENTRY.matcher(normalizedResult);
        int bestWins = -1;
        boolean tie = false;
        String winner = "";
        while (matcher.find()) {
            String name = matcher.group(1).trim();
            int wins = Integer.parseInt(matcher.group(2));
            if (wins > bestWins) {
                bestWins = wins;
                winner = name;
                tie = false;
            } else if (wins == bestWins) {
                tie = true;
            }
        }
        if (!winner.isEmpty() && !tie) {
            return winner;
        }

        String lower = normalizedResult.toLowerCase(Locale.ROOT);
        int wonIndex = lower.indexOf(" won");
        if (wonIndex > 0) {
            return normalizedResult.substring(0, wonIndex).trim();
        }
        return "";
    }

    public static void main(String[] args) throws Exception {
        Config cfg = parseArgs(args);
        DeckCardLists deckA = importDeck(cfg.deckAPath, cfg.deckAName);
        DeckCardLists deckB = importDeck(cfg.deckBPath, cfg.deckBName);

        System.out.println("Connecting to XMage " + cfg.host + ":" + cfg.port + " as " + cfg.username);
        System.out.println("AI seat A: " + cfg.playerTypeA + " (profile=" + cfg.aiProfileA + ")");
        System.out.println("AI seat B: " + cfg.playerTypeB + " (profile=" + cfg.aiProfileB + ")");
        HeadlessClient client = new HeadlessClient();
        SessionImpl session = new SessionImpl(client);
        Connection conn = new Connection();
        conn.setHost(cfg.host);
        conn.setPort(cfg.port);
        conn.setUsername(cfg.username);
        conn.setPassword(cfg.password);
        conn.setProxyType(Connection.ProxyType.NONE);

        if (!cfg.callbackHost.isEmpty()) {
            System.out.println("Using callback host override: " + cfg.callbackHost);
            try {
                connectLocalSession(session, client, conn, cfg.callbackHost);
            } catch (Exception ex) {
                die("local callback connect failed: " + ex.getMessage());
            }
        } else if (!session.connectStart(conn)) {
            die("connectStart failed: " + session.getLastError());
        }
        if (!waitForConnected(session, 20)) {
            die("Failed to establish session connection.");
        }

        UUID roomId = session.getMainRoomId();
        if (roomId == null) {
            die("Could not get main room ID.");
        }
        System.out.println("Connected. roomId=" + roomId);

        int winsA = 0;
        int winsB = 0;
        int unknown = 0;
        List<String> matchDetails = new ArrayList<>();

        try {
            for (int gameIdx = 1; gameIdx <= cfg.games; gameIdx++) {
                Set<UUID> existingMatchIds = new HashSet<>();
                for (MatchView mv : session.getFinishedMatches(roomId)) {
                    if (mv.getMatchId() != null) {
                        existingMatchIds.add(mv.getMatchId());
                    }
                }

                MatchOptions options = buildOptions(cfg);
                TableView table = session.createTable(roomId, options);
                if (table == null || table.getTableId() == null) {
                    die("Failed to create table for game " + gameIdx + ": " + session.getLastError());
                }
                UUID tableId = table.getTableId();
                System.out.println("Created table " + tableId + " seats: " + seatSummary(table));

                boolean joinA = session.joinTable(
                        roomId, tableId, cfg.deckAName + "_ai", cfg.playerTypeA, cfg.aiProfileA, deckA.copy(), ""
                );
                boolean joinB = session.joinTable(
                        roomId, tableId, cfg.deckBName + "_ai", cfg.playerTypeB, cfg.aiProfileB, deckB.copy(), ""
                );
                if (!(joinA && joinB)) {
                    Optional<TableView> maybeTable = session.getTable(roomId, tableId);
                    String seatsNow = maybeTable.isPresent() ? seatSummary(maybeTable.get()) : "<table not found>";
                    die("Failed to join AI seats for game " + gameIdx
                            + " (joinA=" + joinA + ", joinB=" + joinB + ")"
                            + " seats=" + seatsNow
                            + " error=" + session.getLastError());
                }

                if (!session.startMatch(roomId, tableId)) {
                    die("Failed to start match for game " + gameIdx + ": " + session.getLastError());
                }
                System.out.println("Started game " + gameIdx + "/" + cfg.games + " tableId=" + tableId);

                Optional<MatchView> maybeMatch = waitForFinishedMatch(
                        session, roomId, tableId, existingMatchIds, cfg.timeoutSecPerGame
                );
                if (!maybeMatch.isPresent()) {
                    die("Timeout waiting for finished match for game " + gameIdx);
                }

                MatchView mv = maybeMatch.get();
                String players = mv.getPlayers() == null ? "" : mv.getPlayers();
                String result = mv.getResult() == null ? "" : mv.getResult();
                String line = "game=" + gameIdx + " matchId=" + mv.getMatchId()
                        + " players=\"" + players + "\" result=\"" + result + "\"";
                System.out.println("Finished " + line);
                matchDetails.add(line);

                String winnerName = detectWinnerName(result).toLowerCase(Locale.ROOT);
                if (!winnerName.isEmpty() && winnerName.contains(cfg.deckAName.toLowerCase(Locale.ROOT))) {
                    winsA++;
                } else if (!winnerName.isEmpty() && winnerName.contains(cfg.deckBName.toLowerCase(Locale.ROOT))) {
                    winsB++;
                } else {
                    unknown++;
                }
            }
        } finally {
            session.connectStop(false, false);
        }

        System.out.println("Batch complete");
        System.out.println("- " + cfg.deckAName + " wins: " + winsA);
        System.out.println("- " + cfg.deckBName + " wins: " + winsB);
        System.out.println("- unknown results: " + unknown);

        if (!cfg.outputJson.isEmpty()) {
            StringBuilder sb = new StringBuilder();
            sb.append("{\n");
            sb.append("  \"generated_at\": \"").append(jsonEscape(Instant.now().toString())).append("\",\n");
            sb.append("  \"host\": \"").append(jsonEscape(cfg.host)).append("\",\n");
            sb.append("  \"port\": ").append(cfg.port).append(",\n");
            sb.append("  \"deck_a\": \"").append(jsonEscape(cfg.deckAName)).append("\",\n");
            sb.append("  \"deck_b\": \"").append(jsonEscape(cfg.deckBName)).append("\",\n");
            sb.append("  \"player_type_a\": \"").append(jsonEscape(cfg.playerTypeA.toString())).append("\",\n");
            sb.append("  \"player_type_b\": \"").append(jsonEscape(cfg.playerTypeB.toString())).append("\",\n");
            sb.append("  \"ai_profile_a\": ").append(cfg.aiProfileA).append(",\n");
            sb.append("  \"ai_profile_b\": ").append(cfg.aiProfileB).append(",\n");
            sb.append("  \"games_requested\": ").append(cfg.games).append(",\n");
            sb.append("  \"wins\": {\n");
            sb.append("    \"").append(jsonEscape(cfg.deckAName)).append("\": ").append(winsA).append(",\n");
            sb.append("    \"").append(jsonEscape(cfg.deckBName)).append("\": ").append(winsB).append(",\n");
            sb.append("    \"unknown\": ").append(unknown).append("\n");
            sb.append("  },\n");
            sb.append("  \"details\": [\n");
            for (int i = 0; i < matchDetails.size(); i++) {
                sb.append("    \"").append(jsonEscape(matchDetails.get(i))).append("\"");
                if (i + 1 < matchDetails.size()) {
                    sb.append(",");
                }
                sb.append("\n");
            }
            sb.append("  ]\n");
            sb.append("}\n");
            if ("-".equals(cfg.outputJson)) {
                System.out.println("JSON_RESULT: " + compactJsonString(sb.toString()));
            } else {
                Path out = Paths.get(cfg.outputJson);
                if (out.getParent() != null && !Files.isDirectory(out.getParent())) {
                    Files.createDirectories(out.getParent());
                }
                try {
                    Files.write(out, sb.toString().getBytes(StandardCharsets.UTF_8));
                    System.out.println("Wrote JSON summary: " + out);
                } catch (IOException io) {
                    die("Failed writing output JSON: " + io.getMessage());
                }
            }
        }
    }
}

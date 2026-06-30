<?php
/**
 * Live Q&A tracking – receive and store user question/answer with timestamp
 * Used to track live Q&A from the chatbot backend (data/unanswered_questions.json flow).
 *
 * POST: Accept one Q&A entry (or array of entries). Appends to live_qa_log.json with server timestamp.
 * GET:  Return the live log for dashboard/display.
 *
 * URI: e.g.    
 */

set_time_limit(30);
header('Content-Type: application/json; charset=utf-8');
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Methods: GET, POST, OPTIONS');
header('Access-Control-Allow-Headers: Content-Type');

if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') {
    http_response_code(200);
    exit();
}

$servername = "localhost";
$username = "quotep7_root";
$password = 'D[&%jC*SAyhq';
$dbname = "quotep7_quickbooks";
$conn = mysqli_connect($servername, $username, $password, $dbname);

$LOG_FILE = __DIR__ . '/live_qa_log.json';
$MAX_ENTRIES = 5000; // cap log size

/** Normalize one log entry to only the 6 allowed fields. domain_chatbot from request or current host (e.g. quoteplan.net). */
function normalize_entry($e) {
    $question = isset($e['question']) ? trim((string) $e['question']) : '';
    $answer   = isset($e['answer'])   ? (string) $e['answer'] : '';
    if ($question === '') {
        return null;
    }
    $now = date('Y-m-d H:i:s');
    $date = date('Y-m-d');
    $host = isset($_SERVER['HTTP_HOST']) ? trim((string) $_SERVER['HTTP_HOST']) : '';
    $domain_chatbot = isset($e['domain_chatbot']) && (string) $e['domain_chatbot'] !== ''
        ? (string) $e['domain_chatbot']
        : ($host !== '' ? $host : 'domain_chatbot');
    $username_chatbot = isset($e['username_chatbot']) ? (string) $e['username_chatbot'] : 'username_chatbot';
    return [
        'question'        => $question,
        'answer'          => $answer,
        'is_answered'     => isset($e['is_answered']) ? (bool) $e['is_answered'] : true,
        'timestamp'       => isset($e['timestamp']) && $e['timestamp'] !== '' ? $e['timestamp'] : $now,
        'date'            => isset($e['date']) && $e['date'] !== '' ? $e['date'] : $date,
        'domain_chatbot'  => $domain_chatbot,
        'username_chatbot'=> $username_chatbot,
    ];
}

/** Normalize a feedback entry (type=feedback, stars 1-5). Appended to same log. */
function normalize_feedback_entry($e) {
    $stars = isset($e['stars']) ? (int) $e['stars'] : 0;
    if ($stars < 1 || $stars > 5) {
        return null;
    }
    $now = date('Y-m-d H:i:s');
    $date = date('Y-m-d');
    $host = isset($_SERVER['HTTP_HOST']) ? trim((string) $_SERVER['HTTP_HOST']) : '';
    $domain_chatbot = isset($e['domain_chatbot']) && (string) $e['domain_chatbot'] !== ''
        ? (string) $e['domain_chatbot']
        : ($host !== '' ? $host : 'domain_chatbot');
    $username_chatbot = isset($e['username_chatbot']) ? (string) $e['username_chatbot'] : 'username_chatbot';
    $out = [
        'type'            => 'feedback',
        'stars'           => $stars,
        'timestamp'       => $now,
        'date'            => $date,
        'domain_chatbot'  => $domain_chatbot,
        'username_chatbot'=> $username_chatbot,
    ];
    if (isset($e['comment']) && (string) $e['comment'] !== '') {
        $out['comment'] = (string) $e['comment'];
    }
    return $out;
}

/** Strip existing log entry to only the allowed keys (for GET and when merging). Q&A entries: question, answer, etc. Feedback entries: type, stars, etc. */
function entry_to_allowed_only($entry) {
    if (!is_array($entry)) return [];
    if (isset($entry['type']) && $entry['type'] === 'feedback') {
        $allowed = ['type', 'stars', 'timestamp', 'date', 'domain_chatbot', 'username_chatbot', 'comment'];
        $out = [];
        foreach ($allowed as $k) {
            if (array_key_exists($k, $entry)) {
                $out[$k] = $k === 'stars' ? (int) $entry[$k] : $entry[$k];
            }
        }
        if (!isset($out['type']) || $out['type'] !== 'feedback' || !isset($out['stars'])) return [];
        if (!array_key_exists('timestamp', $out)) $out['timestamp'] = date('Y-m-d H:i:s');
        if (!array_key_exists('date', $out)) $out['date'] = date('Y-m-d');
        if (!array_key_exists('domain_chatbot', $out)) $out['domain_chatbot'] = 'domain_chatbot';
        if (!array_key_exists('username_chatbot', $out)) $out['username_chatbot'] = 'username_chatbot';
        return $out;
    }
    $allowed = ['question', 'answer', 'is_answered', 'timestamp', 'domain_chatbot', 'username_chatbot'];
    $out = [];
    foreach ($allowed as $k) {
        if (array_key_exists($k, $entry)) {
            if ($k === 'is_answered') {
                $out[$k] = (bool) $entry[$k];
            } else {
                $out[$k] = $entry[$k];
            }
        }
    }
    if (!isset($out['question'])) return [];
    $out['question'] = trim((string) $out['question']);
    if ($out['question'] === '') return [];
    if (!array_key_exists('answer', $out)) $out['answer'] = '';
    if (!array_key_exists('is_answered', $out)) $out['is_answered'] = true;
    if (!array_key_exists('timestamp', $out)) $out['timestamp'] = date('Y-m-d H:i:s');
    if (!array_key_exists('domain_chatbot', $out)) $out['domain_chatbot'] = 'domain_chatbot';
    if (!array_key_exists('username_chatbot', $out)) $out['username_chatbot'] = 'username_chatbot';
    return $out;
}

// GET – return live log (only question, answer, is_answered, timestamp, domain_chatbot, username_chatbot)
if ($_SERVER['REQUEST_METHOD'] === 'GET') {
    if (!is_file($LOG_FILE) || !is_readable($LOG_FILE)) {
        echo json_encode(['success' => true, 'data' => []]);
        exit();
    }
    $raw = file_get_contents($LOG_FILE);
    $data = json_decode($raw, true);
    if (json_last_error() !== JSON_ERROR_NONE || !is_array($data)) {
        echo json_encode(['success' => true, 'data' => []]);
        exit();
    }
    $data = array_values(array_filter(array_map('entry_to_allowed_only', $data)));
    echo json_encode(['success' => true, 'data' => $data]);
    exit();
}

// POST – append one or more entries
if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    http_response_code(405);
    echo json_encode(['error' => 'Only GET and POST are allowed']);
    exit();
}

$input = file_get_contents('php://input');
$body = json_decode($input, true);

if (json_last_error() !== JSON_ERROR_NONE) {
    http_response_code(400);
    echo json_encode(['error' => 'Invalid JSON']);
    exit();
}

$entries = [];
if (isset($body['type']) && $body['type'] === 'feedback') {
    $entries[] = $body;
} elseif (isset($body['question'])) {
    $entries[] = $body;
} elseif (isset($body['data']) && is_array($body['data'])) {
    $entries = $body['data'];
} elseif (is_array($body) && isset($body[0])) {
    $entries = $body;
} else {
    http_response_code(400);
    echo json_encode(['error' => 'Send JSON with "question" and "answer", or type "feedback" with "stars", or "data" array of entries']);
    exit();
}

$to_append = [];
$feedback_to_append = [];
foreach ($entries as $e) {
    if (isset($e['type']) && $e['type'] === 'feedback') {
        $n = normalize_feedback_entry($e);
        if ($n !== null) {
            $feedback_to_append[] = $n;
        }
    } else {
        $n = normalize_entry($e);
        if ($n !== null) {
            $to_append[] = $n;
        }
    }
}

if (empty($to_append) && empty($feedback_to_append)) {
    http_response_code(400);
    echo json_encode(['error' => 'No valid entries (question required for Q&A, or type "feedback" with stars 1-5)']);
    exit();
}

$existing = [];
if (is_file($LOG_FILE) && is_readable($LOG_FILE)) {
    $raw = file_get_contents($LOG_FILE);
    $existing = json_decode($raw, true);
    if (json_last_error() !== JSON_ERROR_NONE || !is_array($existing)) {
        $existing = [];
    }
    $existing = array_values(array_filter(array_map('entry_to_allowed_only', $existing)));
}

// Duplicate check for Q&A only: only add if this question (trimmed) is not already in the log (last 500 entries)
$recent_limit = 500;
$recent = array_slice($existing, -$recent_limit);
$existing_questions = [];
foreach ($recent as $r) {
    if (isset($r['type']) && $r['type'] === 'feedback') continue;
    $q = isset($r['question']) ? trim((string) $r['question']) : '';
    if ($q !== '') {
        $existing_questions[$q] = true;
    }
}
$to_append_unique = [];
foreach ($to_append as $n) {
    $q = $n['question'];
    if (!isset($existing_questions[$q])) {
        $to_append_unique[] = $n;
        $existing_questions[$q] = true;
    }
}

$existing = array_merge($existing, $to_append_unique, $feedback_to_append);
if (count($existing) > $MAX_ENTRIES) {
    $existing = array_slice($existing, -$MAX_ENTRIES, null, true);
}

if (!is_writable(__DIR__)) {
    http_response_code(500);
    echo json_encode(['error' => 'Server log directory not writable']);
    exit();
}

$written = @file_put_contents(
    $LOG_FILE,
    json_encode($existing, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE),
    LOCK_EX
);

if ($written === false) {
    http_response_code(500);
    echo json_encode(['error' => 'Failed to write log file']);
    exit();
}

// Insert only unique new entries into database (no duplicates)
$db_ok = false;
if ($conn) {
    $stmt = $conn->prepare("INSERT INTO chatbot_logs (question, answer, is_answered, date_var, domain, username) VALUES (?, ?, ?, ?, ?, ?)");
    if ($stmt) {
        $db_ok = true;
        foreach ($to_append_unique as $val) {
            $question = $val['question'] ?? '';
            $answer = $val['answer'] ?? '';
            $is_answered = isset($val['is_answered']) ? (int)(bool)$val['is_answered'] : 1;
            $date_var = $val['date'] ?? date('Y-m-d');
            $domain = $val['domain_chatbot'] ?? '';
            $username = $val['username_chatbot'] ?? '';
            if ($question !== '') {
                $stmt->bind_param("ssisss", $question, $answer, $is_answered, $date_var, $domain, $username);
                $stmt->execute();
            }
        }
        $stmt->close();
    }
}

echo json_encode([
    'success' => true,
    'message' => 'Live Q&A tracked',
    'added'   => count($to_append_unique),
    'feedback_added' => count($feedback_to_append),
    'skipped_duplicates' => count($to_append) - count($to_append_unique),
    'total'   => count($existing),
    'db_saved' => $db_ok,
]);

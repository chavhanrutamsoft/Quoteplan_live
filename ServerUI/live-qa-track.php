<?php
/**
 * Live Q&A tracking – receive and store user question/answer with timestamp
 * Used to track live Q&A from the chatbot backend (data/unanswered_questions.json flow).
 *
 * POST: Accept one Q&A entry (or array of entries). Appends to live_qa_log.json with server timestamp.
 * GET:  Return the live log for dashboard/display.
 *
 * URI: e.g. https://quoteplan.us/ChatbotUI/live-qa-track.php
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

$LOG_FILE = __DIR__ . '/live_qa_log.json';
$MAX_ENTRIES = 5000; // cap log size

/** Normalize one log entry to only the 6 allowed fields. domain_chatbot from request or current host (e.g. quoteplan.us). */
function normalize_entry($e) {
    $question = isset($e['question']) ? trim((string) $e['question']) : '';
    $answer   = isset($e['answer'])   ? (string) $e['answer'] : '';
    if ($question === '') {
        return null;
    }
    $now = date('Y-m-d H:i:s');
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
        'domain_chatbot'  => $domain_chatbot,
        'username_chatbot'=> $username_chatbot,
    ];
}

/** Strip existing log entry to only the 6 allowed keys (for GET and when merging). */
function entry_to_allowed_only($entry) {
    if (!is_array($entry)) return [];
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
if (isset($body['question'])) {
    $entries[] = $body;
} elseif (isset($body['data']) && is_array($body['data'])) {
    $entries = $body['data'];
} elseif (is_array($body) && isset($body[0])) {
    $entries = $body;
} else {
    http_response_code(400);
    echo json_encode(['error' => 'Send JSON with "question" and "answer", or "data" array of entries']);
    exit();
}

$to_append = [];
foreach ($entries as $e) {
    $n = normalize_entry($e);
    if ($n !== null) {
        $to_append[] = $n;
    }
}

if (empty($to_append)) {
    http_response_code(400);
    echo json_encode(['error' => 'No valid entries (question required)']);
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

$existing = array_merge($existing, $to_append);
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

echo json_encode([
    'success' => true,
    'message' => 'Live Q&A tracked',
    'added'   => count($to_append),
    'total'   => count($existing),
]);

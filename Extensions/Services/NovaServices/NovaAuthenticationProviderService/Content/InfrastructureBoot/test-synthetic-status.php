<?php

declare(strict_types=1);

use Celestia\Status\SyntheticStatus;

require __DIR__.'/synthetic-status.php';

function checkStatus(bool $condition, string $message): void
{
    if (! $condition) {
        throw new RuntimeException($message);
    }
}

function rejected(callable $fn): void
{
    try {
        $fn();
    } catch (RuntimeException) {
        return;
    }
    throw new LogicException('Expected request rejection');
}

$client = 'd8893456-a024-4db4-b9bb-0e2176010fd9';
$secret = bin2hex(random_bytes(32));
$reporter = bin2hex(random_bytes(32));
$token = rtrim(strtr(base64_encode(random_bytes(32)), '+/', '-_'), '=');
$policy = ['mode' => 'default', 'selected' => []];
$authStatus = 200;
$outcomes = [];
$sent = [];
$called = [];
$transport = static function (string $url, array $headers, ?array $body, bool $control) use (
    $client, $secret, $reporter, $token, &$policy, &$authStatus, &$outcomes, &$sent, &$called
): array {
    $base = 'http://127.0.0.1:8080';
    if ($url === 'http://172.30.240.11:8080/api/status/health-probes/auth-api') {
        checkStatus($headers === ['X-Auth-Api-Reporter-Token: '.$reporter], 'Wrong reporter identity');
        if ($body === null) {
            checkStatus($control, 'Missing policy flag');

            return [200, $policy];
        }
        checkStatus(! $control, 'Report response retained');
        $sent[] = $body;

        return [204, null];
    }
    if ($url === $base.'/api/v1/internal/probes/token') {
        checkStatus($control && $headers === ['Authorization: Basic '.base64_encode($client.':'.$secret)], 'Bad client grant');
        checkStatus($body === ['grant_type' => 'client_credentials', 'scope' => 'nova.probes.read',
            'audience' => 'nova.probes'], 'Unexpected scope');

        return [$authStatus, $authStatus === 200 ? ['access_token' => $token, 'token_type' => 'Bearer',
            'expires_in' => 60, 'scope' => 'nova.probes.read'] : null];
    }
    checkStatus($body === null && ! $control && str_starts_with($url, $base.'/'), 'Non-local or non-read probe');
    $path = substr($url, strlen($base));
    $called[] = $path;
    $private = str_starts_with($path, '/api/v1/internal/probes/auth-api/');
    checkStatus($headers === ($private ? ['Authorization: Bearer '.$token] : []), 'Credential outside its audience');
    usleep(1000);

    return [$outcomes[$path] ?? ($private ? 204 : 200), null];
};

rejected(fn () => new SyntheticStatus($transport, $client, $secret, $secret));
rejected(fn () => new SyntheticStatus($transport, $client, $secret, $reporter, 'runtime,http://example.test/'));
$worker = new SyntheticStatus($transport, $client, $secret, $reporter);
$authStatus = 401;
rejected(fn () => $worker->cycle());
checkStatus($sent === [] && $called === [], 'Checks started before activation');
$authStatus = 200;
checkStatus($worker->cycle() && count($called) === 6 && $sent[0]['level'] === 'operational', 'Default set failed');
$policy = ['mode' => 'all', 'selected' => []];
$called = [];
checkStatus($worker->cycle() && count(array_unique($called)) === 12, 'Reviewed set incomplete');
$policy = ['mode' => 'selected', 'selected' => ['contracts', 'profiles', 'redis']];
$private = '/api/v1/internal/probes/auth-api/';
$outcomes = [$private.'profiles' => 503];
$called = [];
checkStatus($worker->cycle(), 'Partial cycle failed');
$sample = $sent[2];
checkStatus($called === ['/api/v1/authentication-providers/contracts', $private.'profiles', $private.'redis'], 'Wrong selection');
checkStatus($sample['level'] === 'degraded' && $sample['results']['profiles'] === null
    && $sample['avg_response_ms'] === (int) round(array_sum($sample['results']) / 2), 'Wrong partial result');
$outcomes = array_fill_keys($called, 503);
checkStatus($worker->cycle() && $sent[3]['level'] === 'outage' && $sent[3]['avg_response_ms'] === null, 'Invented latency');
$outcomes = [$private.'redis' => 401];
checkStatus(! $worker->cycle() && count($sent) === 4, 'Published an authorization failure');
foreach ([['runtime', 'runtime'], ['../login'], ['http://example.test'], ['logout'], [], ['contracts', 'all']] as $invalid) {
    $policy = ['mode' => 'selected', 'selected' => $invalid];
    rejected(fn () => $worker->cycle());
}
$policy = ['mode' => 'all', 'selected' => [], 'origin' => 'https://example.test'];
rejected(fn () => $worker->cycle());
foreach ([$client, $secret, $reporter, $token] as $privateData) {
    checkStatus(! str_contains(json_encode($sent), $privateData), 'Report contains a credential');
}

// Exercise the real cURL transport against an ephemeral loopback socket only.
function localProbe(string $response, bool $control): array
{
    $listener = stream_socket_server('tcp://127.0.0.1:0', $errno, $error);
    checkStatus($listener !== false, 'Fixture bind failed');
    $url = 'http://'.stream_socket_get_name($listener, false).'/check';
    $pid = pcntl_fork();
    checkStatus($pid >= 0, 'Fixture fork failed');
    if ($pid === 0) {
        $connection = stream_socket_accept($listener, 3);
        if (! $connection) {
            exit(2);
        }
        stream_set_timeout($connection, 3);
        $request = fgets($connection);
        while (($header = fgets($connection)) && $header !== "\r\n") {
        }
        @fwrite($connection, $response);
        fclose($connection);
        fclose($listener);
        exit($request === "GET /check HTTP/1.1\r\n" ? 0 : 3);
    }
    fclose($listener);
    $send = new ReflectionMethod(SyntheticStatus::class, 'http');
    ob_start();
    $result = $send->invoke(null, $url, [], null, $control);
    checkStatus(ob_get_clean() === '', 'Endpoint payload reached stdout');
    pcntl_waitpid($pid, $exit);
    checkStatus(pcntl_wexitstatus($exit) === 0, 'Unexpected fixture request');

    return $result;
}

$json = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n";
checkStatus(localProbe($json.'{"private":"discarded"}', false) === [200, null], 'Unexpected body retention');
checkStatus(localProbe($json.'{"mode":"all","selected":[]}', true) === [200, ['mode' => 'all', 'selected' => []]], 'Invalid policy decoding');
checkStatus(localProbe($json.str_repeat('x', 3000), true) === [0, null], 'Oversized control body accepted');
checkStatus(localProbe($json.str_repeat('x', 300000), false) === [0, null], 'Oversized probe body accepted');
checkStatus(localProbe("HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nConnection: close\r\n\r\n", false) === [302, null], 'Redirect followed');
fwrite(STDOUT, "Synthetic status worker checks passed.\n");

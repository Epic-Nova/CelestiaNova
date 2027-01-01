<?php

declare(strict_types=1);

namespace Celestia\Status;

use Closure;
use RuntimeException;
use Throwable;

/**
 * Owner runtime monitor. Destinations, methods and credentials are bound here,
 * independently of NovaVerse's reviewed, selectable check IDs.
 */
final class SyntheticStatus
{
    private const AUTH = 'http://127.0.0.1:8080';

    private const REPORT = 'http://172.30.240.11:8080/api/status/health-probes/auth-api';

    private const TOKEN = self::AUTH.'/api/v1/internal/probes/token';

    private const PUBLIC_READS = [
        'ready' => '/up',
        'bootstrap' => '/api/v1/authentication/bootstrap',
        'contracts' => '/api/v1/authentication-providers/contracts',
    ];

    private const PROTECTED_READS = [
        'runtime', 'auth-database', 'restrictions-database', 'application-database',
        'redis', 'signing', 'password-provider', 'profiles', 'discovery',
    ];

    private const DEFAULTS = ['ready', 'bootstrap', 'contracts', 'runtime', 'auth-database', 'redis'];

    private bool $activated = false;

    public function __construct(
        private readonly Closure $request,
        #[\SensitiveParameter] private readonly string $client,
        #[\SensitiveParameter] private readonly string $secret,
        #[\SensitiveParameter] private readonly string $reporter,
        private readonly string $defaults = '',
    ) {
        if (! preg_match('/\A[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\z/', $client)
            || ! preg_match('/\A[a-f0-9]{64}\z/', $secret) || ! preg_match('/\A[a-f0-9]{64}\z/', $reporter)
            || hash_equals($secret, $reporter)) {
            throw new RuntimeException('Invalid status credentials.');
        }
        $this->selection(['mode' => 'default', 'selected' => []]);
    }

    private static function read(string $path): string
    {
        $info = @lstat($path);
        if (! $info || ($info['mode'] & 0177777) !== 0100600 || $info['size'] > 65 || $info['nlink'] !== 1
            || (function_exists('posix_geteuid') && $info['uid'] !== posix_geteuid())) {
            throw new RuntimeException('Status configuration unavailable.');
        }
        $value = @file_get_contents($path, length: 66);
        if (! is_string($value)) {
            throw new RuntimeException('Status configuration unavailable.');
        }

        return str_ends_with($value, "\n") ? substr($value, 0, -1) : $value;
    }

    public static function production(): self
    {
        if (getenv('APP_ENV') !== 'production' || getenv('CELESTIA_STATUS_REPORTER') !== '1'
            || getenv('CELESTIA_AUTH_REPLICA') === 'migrate' || getenv('INFRA_DEV_SANDBOX') === 'development'
            || getenv('INFRA_SYNTHETIC_PROBE_CLIENT_ID_FILE') !== '/run/auth/synthetic-probe.id'
            || getenv('INFRA_SYNTHETIC_PROBE_TOKEN_FILE') !== '/run/auth/synthetic-probe.token'
            || ! extension_loaded('curl')) {
            throw new RuntimeException('Status reporter is not enabled.');
        }

        return new self(self::http(...), self::read('/run/auth/synthetic-probe.id'),
            self::read('/run/auth/synthetic-probe.token'), self::read('/run/auth/status-reporter-token'),
            (string) getenv('CELESTIA_STATUS_PROBES'));
    }

    /** @return list<string> */
    private function selection(array $policy): array
    {
        $mode = $policy['mode'] ?? null;
        $ids = $policy['selected'] ?? null;
        if (count($policy) !== 2 || ! in_array($mode, ['default', 'all', 'selected'], true)
            || ! is_array($ids) || ! array_is_list($ids) || ($mode === 'selected') !== ($ids !== [])) {
            throw new RuntimeException('Invalid probe policy.');
        }
        $available = [...array_keys(self::PUBLIC_READS), ...self::PROTECTED_READS];
        if ($mode === 'all' || ($mode === 'default' && $this->defaults === 'all')) {
            return $available;
        }
        if ($mode === 'default') {
            $ids = $this->defaults === '' ? self::DEFAULTS : explode(',', $this->defaults);
        }
        $result = [];
        foreach ($ids as $id) {
            if (! is_string($id) || ! in_array($id, $available, true) || in_array($id, $result, true)) {
                throw new RuntimeException('Invalid probe selection.');
            }
            $result[] = $id;
        }

        return $result;
    }

    private function access(): ?string
    {
        [$status, $payload] = ($this->request)(self::TOKEN, ['Authorization: Basic '.base64_encode($this->client.':'.$this->secret)],
            ['grant_type' => 'client_credentials', 'scope' => 'nova.probes.read', 'audience' => 'nova.probes'], true);
        if ($status === 200 && is_array($payload) && count($payload) === 4
            && ($payload['scope'] ?? null) === 'nova.probes.read' && ($payload['token_type'] ?? null) === 'Bearer'
            && ($payload['expires_in'] ?? null) === 60 && is_string($payload['access_token'] ?? null)
            && preg_match('/\A[A-Za-z0-9_-]{43}\z/', $payload['access_token'])) {
            $this->activated = true;

            return $payload['access_token'];
        }
        // An unavailable runtime after activation differs from a denied or
        // unprovisioned identity. Never report failed authorization as downtime.
        if ($this->activated && ($status === 0 || $status >= 500)) {
            return null;
        }
        $this->activated = false;
        throw new RuntimeException('Probe authorization unavailable.');
    }

    public function cycle(): bool
    {
        $headers = ['X-Auth-Api-Reporter-Token: '.$this->reporter];
        [$status, $policy] = ($this->request)(self::REPORT, $headers, null, true);
        if ($status !== 200 || ! is_array($policy)) {
            return false;
        }
        $selected = $this->selection($policy);
        $access = $this->access();
        $results = [];
        foreach ($selected as $id) {
            $public = isset(self::PUBLIC_READS[$id]);
            if (! $public && $access === null) {
                $results[$id] = null;

                continue;
            }
            $path = self::PUBLIC_READS[$id] ?? '/api/v1/internal/probes/auth-api/'.$id;
            $started = hrtime(true);
            [$code] = ($this->request)(self::AUTH.$path, $public ? [] : ['Authorization: Bearer '.$access], null, false);
            $elapsed = (int) round((hrtime(true) - $started) / 1_000_000);
            if (! $public && in_array($code, [401, 403], true)) {
                $this->activated = false;

                return false;
            }
            $results[$id] = $code === ($public ? 200 : 204) && $elapsed <= 2500 ? $elapsed : null;
        }
        unset($access);
        $successful = array_filter($results, 'is_int');
        $level = $successful === [] ? 'outage' : (count($successful) === count($results) ? 'operational' : 'degraded');
        $sample = [
            'mode' => $policy['mode'], 'measured_at' => gmdate('Y-m-d\TH:i:s\Z'), 'results' => $results,
            'level' => $level,
            'avg_response_ms' => $successful === [] ? null : (int) round(array_sum($successful) / count($successful)),
        ];
        [$status] = ($this->request)(self::REPORT, $headers, $sample, false);

        return $status === 204;
    }

    /**
     * Only the two bounded control responses are decoded. Endpoint bodies are
     * streamed to a discard callback, without retaining, parsing or logging them.
     */
    private static function http(string $url, #[\SensitiveParameter] array $headers, ?array $data, bool $control): array
    {
        $curl = curl_init($url);
        $headers[] = 'Accept: application/json';
        $headers[] = 'Accept-Encoding: identity';
        $headers[] = 'Cache-Control: no-cache';
        if ($data !== null) {
            $headers[] = 'Content-Type: application/json';
            curl_setopt($curl, CURLOPT_POSTFIELDS, json_encode($data, JSON_THROW_ON_ERROR));
        }
        $size = 0;
        $head = 0;
        $body = '';
        $max = $control ? 2048 : 262144;
        curl_setopt_array($curl, [
            CURLOPT_HTTPHEADER => $headers, CURLOPT_FOLLOWLOCATION => false, CURLOPT_MAXREDIRS => 0,
            CURLOPT_PROTOCOLS => CURLPROTO_HTTP, CURLOPT_PROXY => '', CURLOPT_NETRC => CURL_NETRC_IGNORED,
            CURLOPT_NOSIGNAL => true, CURLOPT_CONNECTTIMEOUT_MS => 400, CURLOPT_TIMEOUT_MS => $control || $data !== null ? 2000 : 1400,
            CURLOPT_MAXFILESIZE => $max,
            CURLOPT_HEADERFUNCTION => static function ($handle, string $part) use (&$head): int {
                $head += strlen($part);

                return $head <= 8192 ? strlen($part) : 0;
            },
            CURLOPT_WRITEFUNCTION => static function ($handle, string $chunk) use (&$body, &$size, $control, $max): int {
                $size += strlen($chunk);
                if ($size > $max) {
                    return 0;
                }
                if ($control) {
                    $body .= $chunk;
                }

                return strlen($chunk);
            },
        ]);
        if (! curl_exec($curl)) {
            return [0, null];
        }
        $code = curl_getinfo($curl, CURLINFO_RESPONSE_CODE);
        $type = strtolower(trim(explode(';', (string) curl_getinfo($curl, CURLINFO_CONTENT_TYPE))[0]));
        if ($code === 200 && $url !== self::AUTH.'/up' && ($type !== 'application/json' || $size === 0)) {
            return [502, null];
        }

        return [$code, $control && $code === 200 ? json_decode($body, true, 6, JSON_THROW_ON_ERROR) : null];
    }

    public function run(): never
    {
        $previous = null;
        while (true) {
            $start = hrtime(true);
            try {
                $accepted = $this->cycle();
            } catch (Throwable) {
                $accepted = false;
            }
            if ($accepted !== $previous) {
                fwrite(STDERR, $accepted ? "Synthetic status reports active.\n" : "Synthetic status report unavailable.\n");
                $previous = $accepted;
            }
            usleep(max(0, 30_000_000 - intdiv(hrtime(true) - $start, 1000)));
        }
    }
}

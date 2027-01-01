<?php

declare(strict_types=1);

use App\Services\Health\ServiceHealthReporter;
use Celestia\Status\SyntheticStatus;
use Illuminate\Contracts\Console\Kernel;
use Illuminate\Support\Facades\Http;

if (getenv('CELESTIA_STATUS_REPORTER') === '1') {
    try {
        require __DIR__.'/synthetic-status.php';
        SyntheticStatus::production()->run();
    } catch (Throwable) {
        fwrite(STDERR, "Synthetic status reporter configuration unavailable.\n");
        exit(1);
    }
}

require '/srv/auth/vendor/autoload.php';
$app = require '/srv/auth/bootstrap/app.php';
$app->make(Kernel::class)->bootstrap();
$token = @file_get_contents('/run/auth/status-reporter-token', length: 66);
if (! $app->environment('local') || getenv('INFRA_DEV_SANDBOX') !== 'development'
    || ! is_string($token) || preg_match('/\A([a-f0-9]{64})\n?\z/', $token, $parts) !== 1) {
    fwrite(STDERR, "Scoped Dev status reporter is unavailable.\n");
    exit(1);
}
$token = $parts[1];
unset($parts);

$levels = ['healthy' => 'operational', 'degraded' => 'degraded', 'unhealthy' => 'outage', 'unknown' => 'unknown'];
$reporter = $app->make(ServiceHealthReporter::class);
$previousError = null;
while (true) {
    $started = hrtime(true);
    try {
        $snapshot = $reporter->collect();
        $parent = [
            'reference' => 'auth-api',
            'level' => $levels[$snapshot['status']],
            'last_reported_at' => $snapshot['measured_at'],
            'avg_response_ms' => $snapshot['duration_ms'],
            'sub_services' => [],
        ];
        foreach ($snapshot['components'] as $key => $component) {
            if ($component['measured_at'] === null) {
                continue;
            }
            $sample = ['reference' => 'auth-api-'.str_replace('_', '-', $key),
                'level' => $levels[$component['status']], 'last_reported_at' => $component['measured_at']];
            if ($component['duration_ms'] !== null) {
                $sample['avg_response_ms'] = $component['duration_ms'];
            }
            if ($component['measurements'] !== []) {
                $sample['measurements'] = $component['measurements'];
            }
            $parent['sub_services'][] = $sample;
        }
        $response = Http::acceptJson()->asJson()->withoutRedirecting()->connectTimeout(2)->timeout(4)
            ->withOptions(['stream' => true, 'proxy' => ''])
            ->withHeader('X-Auth-Api-Reporter-Token', $token)
            ->post('http://novaverse-status:8080/api/status/health-report', ['services' => [$parent]]);
        $response->toPsrResponse()->getBody()->close();
        $error = $response->ok() ? null : 'HTTP '.$response->status();
    } catch (Throwable) {
        $error = 'transport or collection unavailable';
    }
    if ($error !== $previousError) {
        fwrite(STDERR, $error === null ? "Status reports resumed.\n" : "Status report rejected ($error).\n");
        $previousError = $error;
    }
    usleep(max(0, 30_000_000 - intdiv(hrtime(true) - $started, 1000)));
}

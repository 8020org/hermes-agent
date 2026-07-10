<?php

declare(strict_types=1);

/** @var array<string, mixed> $_ */
\OCP\Util::addStyle('agent', 'agent');

$urlGenerator = \OC::$server->getURLGenerator();
$nonce = \OC::$server->getContentSecurityPolicyNonceManager()->getNonce();
$manifestPath = __DIR__ . '/../js/web/.vite/manifest.json';
$entry = null;
$styles = [];

if (is_file($manifestPath)) {
    $manifest = json_decode((string) file_get_contents($manifestPath), true, 512, JSON_THROW_ON_ERROR);
    $candidate = $manifest['src/main.tsx'] ?? $manifest['index.html'] ?? null;
    if (is_array($manifest) && is_array($candidate)) {
        $entry = $candidate;
        foreach (($entry['css'] ?? []) as $cssFile) {
            if (is_string($cssFile)) {
                $styles[] = $cssFile;
            }
        }
    }
}

$config = [
    'appId' => (string) ($_['appId'] ?? 'agent'),
    'basePath' => (string) ($_['basePath'] ?? '/apps/agent'),
    'apiBasePath' => (string) ($_['apiBasePath'] ?? '/apps/agent/api'),
    'assetBasePath' => (string) ($_['assetBasePath'] ?? '/apps/agent'),
];

foreach ($styles as $styleFile) {
    ?><link rel="stylesheet" href="<?php p($urlGenerator->linkTo('agent', 'js/web/' . $styleFile)); ?>"><?php
}
?>

<?php if ($entry !== null && is_string($entry['file'] ?? null)) { ?>
    <div id="root" class="agent-root"></div>
<?php } else { ?>
    <main id="agent-app" class="agent-app">
        <section class="agent-placeholder" aria-labelledby="agent-title">
            <p class="agent-eyebrow">Agent</p>
            <h1 id="agent-title">Agent Workbench</h1>
            <p>The product route is reserved. Build the web UI to mount it here under <code>/apps/agent</code>.</p>
        </section>
    </main>
<?php } ?>

<script nonce="<?php p($nonce); ?>">
    window.__AGENT_CONFIG__ = <?php echo json_encode($config, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES); ?>;
    window.__HERMES_BASE_PATH__ = window.__AGENT_CONFIG__.basePath;
    window.__HERMES_DASHBOARD_EMBEDDED_CHAT__ = true;
    window.__HERMES_AUTH_REQUIRED__ = true;
</script>

<?php if ($entry !== null && is_string($entry['file'] ?? null)) { ?>
    <script nonce="<?php p($nonce); ?>" type="module" src="<?php p($urlGenerator->linkTo('agent', 'js/web/' . $entry['file'])); ?>"></script>
<?php } ?>

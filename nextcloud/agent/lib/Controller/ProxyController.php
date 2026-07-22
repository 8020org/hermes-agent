<?php

declare(strict_types=1);

namespace OCA\Agent\Controller;

use OCP\AppFramework\Controller;
use OCP\AppFramework\Http\Attribute\NoAdminRequired;
use OCP\AppFramework\Http\Attribute\NoCSRFRequired;
use OCP\AppFramework\Http\DataResponse;
use OCP\AppFramework\Http\TextPlainResponse;
use OCP\Http\Client\IClientService;
use OCP\IConfig;
use OCP\IRequest;
use OCP\IUserSession;

class ProxyController extends Controller {
    private const RUNTIME_URL_CONFIG = 'agent.runtime_url';
    private const RUNTIME_TOKEN_CONFIG = 'agent.runtime_session_token';
    private const RUNTIME_TOKEN_FILE_CONFIG = 'agent.runtime_session_token_file';
    private const BRIDGE_URL_CONFIG = 'agent.bridge_url';
    private const BRIDGE_TOKEN_CONFIG = 'agent.bridge_internal_token';
    private const BRIDGE_TOKEN_FILE_CONFIG = 'agent.bridge_internal_token_file';
    private const SESSION_HEADER = 'X-Hermes-Session-Token';

    public function __construct(
        string $AppName,
        IRequest $request,
        private IClientService $clientService,
        private IConfig $config,
        private IUserSession $userSession
    ) {
        parent::__construct($AppName, $request);
    }

    /**
     * @NoAdminRequired
     * @NoCSRFRequired
     */
    #[NoAdminRequired]
    #[NoCSRFRequired]
    public function api(string $path = ''): DataResponse|TextPlainResponse {
        if ($path === 'auth/ws-ticket') {
            return $this->mintWsTicket();
        }

        if (strtolower($this->request->getHeader('Upgrade')) === 'websocket') {
            return new DataResponse([
                'status' => 'websocket_bridge_required',
                'path' => $path,
                'message' => 'WebSocket upgrades require the Agent bridge/edge route.',
            ], 426);
        }

        $runtimeUrl = $this->runtimeUrl();
        if ($runtimeUrl === '') {
            return new DataResponse([
                'status' => 'runtime_not_configured',
                'message' => 'Set the server-side system config value agent.runtime_url.',
            ], 503);
        }

        $target = $runtimeUrl . '/api/' . ltrim($path, '/');
        $queryString = (string) ($this->request->server['QUERY_STRING'] ?? '');
        if ($queryString !== '') {
            $target .= '?' . $queryString;
        }

        $headers = $this->upstreamHeaders();
        $token = $this->runtimeSessionToken();
        if ($token !== '') {
            $headers[self::SESSION_HEADER] = $token;
        }
        if ($runtimeUrl === $this->bridgeUrl()) {
            $bridgeToken = $this->bridgeInternalToken();
            if ($bridgeToken !== '') {
                $headers['Authorization'] = 'Bearer ' . $bridgeToken;
            }
        }

        $method = strtoupper($this->request->getMethod());
        $options = [
            'headers' => $headers,
            'timeout' => 120,
            'connect_timeout' => 10,
            'allow_redirects' => false,
        ];

        if (!in_array($method, ['GET', 'HEAD'], true)) {
            $options['body'] = (string) file_get_contents('php://input');
        }

        try {
            $response = $this->clientService->newClient()->request($method, $target, $options);
        } catch (\Throwable $e) {
            return new DataResponse([
                'status' => 'runtime_proxy_failed',
                'message' => $e->getMessage(),
            ], 502);
        }

        $body = $response->getBody();
        if (is_resource($body)) {
            $body = (string) stream_get_contents($body);
        }

        $downstream = new TextPlainResponse((string) $body, $response->getStatusCode());
        foreach ($this->downstreamHeaders($response->getHeaders()) as $name => $value) {
            $downstream->addHeader($name, $value);
        }

        return $downstream;
    }

    private function mintWsTicket(): DataResponse {
        $bridgeUrl = $this->bridgeUrl();
        $bridgeToken = $this->bridgeInternalToken();
        if ($bridgeUrl === '' || $bridgeToken === '') {
            return new DataResponse([
                'status' => 'bridge_not_configured',
                'message' => 'Set agent.bridge_url and agent.bridge_internal_token_file.',
            ], 503);
        }

        $headers = [
            'Authorization' => 'Bearer ' . $bridgeToken,
            'Accept' => 'application/json',
            'Content-Type' => 'application/json',
            'X-Request-Id' => $this->request->getId(),
        ];

        $user = $this->userSession->getUser();
        if ($user !== null) {
            $headers['X-Nextcloud-User-Id'] = $user->getUID();
            $headers['X-Nextcloud-Display-Name'] = $user->getDisplayName();
        }

        try {
            $response = $this->clientService->newClient()->request(
                'POST',
                $bridgeUrl . '/api/auth/ws-ticket',
                [
                    'headers' => $headers,
                    'body' => '{}',
                    'timeout' => 10,
                    'connect_timeout' => 3,
                    'allow_redirects' => false,
                ]
            );
        } catch (\Throwable $e) {
            return new DataResponse([
                'status' => 'bridge_ticket_failed',
                'message' => $e->getMessage(),
            ], 502);
        }

        $body = $response->getBody();
        if (is_resource($body)) {
            $body = (string) stream_get_contents($body);
        }

        $payload = json_decode((string) $body, true);
        if (!is_array($payload)) {
            return new DataResponse([
                'status' => 'bridge_ticket_invalid_response',
            ], 502);
        }

        return new DataResponse($payload, $response->getStatusCode());
    }

    private function runtimeUrl(): string {
        return rtrim($this->config->getSystemValueString(self::RUNTIME_URL_CONFIG, ''), '/');
    }

    private function bridgeUrl(): string {
        return rtrim($this->config->getSystemValueString(self::BRIDGE_URL_CONFIG, ''), '/');
    }

    private function runtimeSessionToken(): string {
        $token = $this->config->getSystemValueString(self::RUNTIME_TOKEN_CONFIG, '');
        if ($token !== '') {
            return $token;
        }

        $tokenFile = $this->config->getSystemValueString(self::RUNTIME_TOKEN_FILE_CONFIG, '');
        if ($tokenFile === '' || !is_readable($tokenFile)) {
            return '';
        }

        return trim((string) file_get_contents($tokenFile));
    }

    private function bridgeInternalToken(): string {
        $token = $this->config->getSystemValueString(self::BRIDGE_TOKEN_CONFIG, '');
        if ($token !== '') {
            return $token;
        }

        $tokenFile = $this->config->getSystemValueString(self::BRIDGE_TOKEN_FILE_CONFIG, '');
        if ($tokenFile === '' || !is_readable($tokenFile)) {
            return '';
        }

        return trim((string) file_get_contents($tokenFile));
    }

    /**
     * Forward only request headers that describe representation or routing.
     * Browser/runtime auth is translated server-side.
     *
     * @return array<string, string>
     */
    private function upstreamHeaders(): array {
        $headers = [];
        foreach (['Accept', 'Content-Type'] as $name) {
            $value = $this->request->getHeader($name);
            if ($value !== '') {
                $headers[$name] = $value;
            }
        }

        $headers['X-Forwarded-Prefix'] = '/apps/agent';
        $user = $this->userSession->getUser();
        if ($user !== null) {
            $headers['X-Nextcloud-User-Id'] = $user->getUID();
            $headers['X-Nextcloud-Display-Name'] = $user->getDisplayName();
        }
        return $headers;
    }

    /**
     * @param array<string, mixed> $headers
     * @return array<string, string>
     */
    private function downstreamHeaders(array $headers): array {
        $allowed = [
            'cache-control',
            'content-disposition',
            'content-type',
            'etag',
            'last-modified',
        ];
        $result = [];

        foreach ($headers as $name => $value) {
            $lower = strtolower((string) $name);
            if (!in_array($lower, $allowed, true)) {
                continue;
            }
            if (is_array($value)) {
                $value = implode(', ', array_map('strval', $value));
            }
            $result[(string) $name] = (string) $value;
        }

        return $result;
    }
}

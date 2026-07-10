<?php

declare(strict_types=1);

namespace OCA\Agent\Controller;

use OCA\Agent\AppInfo\Application;
use OCP\AppFramework\Controller;
use OCP\AppFramework\Http\Attribute\NoAdminRequired;
use OCP\AppFramework\Http\Attribute\NoCSRFRequired;
use OCP\AppFramework\Http\TemplateResponse;
use OCP\IRequest;

class PageController extends Controller {
    public function __construct(
        string $AppName,
        IRequest $request
    ) {
        parent::__construct($AppName, $request);
    }

    /**
     * @NoAdminRequired
     * @NoCSRFRequired
     */
    #[NoAdminRequired]
    #[NoCSRFRequired]
    public function index(): TemplateResponse {
        return new TemplateResponse(Application::APP_ID, 'index', [
            'appId' => Application::APP_ID,
            'basePath' => '/apps/agent',
            'apiBasePath' => '/apps/agent/api',
            'assetBasePath' => '/apps/agent',
        ]);
    }

    /**
     * @NoAdminRequired
     * @NoCSRFRequired
     */
    #[NoAdminRequired]
    #[NoCSRFRequired]
    public function route(string $path = ''): TemplateResponse {
        return $this->index();
    }
}

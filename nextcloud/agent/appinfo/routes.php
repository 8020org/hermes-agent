<?php

declare(strict_types=1);

return [
    'routes' => [
        ['name' => 'page#index', 'url' => '/', 'verb' => 'GET'],
        ['name' => 'proxy#api', 'url' => '/api/{path}', 'verb' => 'GET|POST|PUT|PATCH|DELETE', 'requirements' => ['path' => '.+']],
        ['name' => 'page#route', 'url' => '/{path}', 'verb' => 'GET', 'requirements' => ['path' => '.+']],
    ],
];

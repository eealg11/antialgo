/**
 * Code.gs
 * Google Apps Script (GAS) 웹 앱 진입점 및 FastAPI A* 백엔드 통신 프록시
 * - 주제: A* 알고리즘 기반 주요 거점(교차로·지점) 최단 경로 네비게이션 및 동작 모형 시각화
 *
 * [서버 URL 조회 우선순위]
 * 1순위: PropertiesService.getScriptProperties()의 'PYTHON_SERVER_URL' / 'CLOUD_RUN_URL' / 'SERVICE_URL'
 *        (Cloud Run 배포 후 gas-url-sync 웹훅 또는 웹 앱 상단의 서버 URL 설정 모달에서 저장)
 * 2순위: 아래 CLOUD_RUN_URL 상수 (수동 기본 URL)
 */

// ============================================================================
// [설정] Google Cloud Run FastAPI 백엔드 기본 URL (배포 후 자동/수동 등록)
// ============================================================================
var CLOUD_RUN_URL = "https://asharpalgo-server-5ktiuf5cga-uc.a.run.app";

/**
 * GAS HTML 템플릿 부분 파일(예: style.html)을 index.html 본문에 삽입하는 헬퍼 함수
 * index.html 내부에서 <?!= include('style'); ?> 형태로 호출됩니다.
 *
 * @param {string} filename - 포함할 HTML 파일명 (확장자 제외)
 * @return {string} 파일 HTML 문자열
 */
function include(filename) {
  return HtmlService.createHtmlOutputFromFile(filename).getContent();
}

/**
 * GAS 웹 앱 진입점 (HTTP GET)
 * HtmlTemplate을 평가해 style.html이 포함된 index.html을 반환합니다.
 *
 * @param {object} e - HTTP GET 요청 파라미터 객체
 * @return {HtmlOutput} 렌더링된 웹 앱 페이지
 */
function doGet(e) {
  return HtmlService.createTemplateFromFile('index')
    .evaluate()
    .setTitle('A* PathFinder | 네비게이션 최단 경로 및 A* 알고리즘 시각화')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1.0, viewport-fit=cover')
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

/**
 * Cloud Run 배포 URL 자동 동기화 웹훅 (HTTP POST)
 * 배포 스크립트(gas-url-sync)가 전달한 serviceUrl을 ScriptProperties에 영구 저장합니다.
 *
 * @param {object} e - HTTP POST 요청 객체
 * @return {TextOutput} JSON 처리 결과
 */
function doPost(e) {
  try {
    var contents = e && e.postData ? e.postData.contents : '';
    var payload = contents ? JSON.parse(contents) : {};
    var targetUrl = payload.serviceUrl || payload.url || payload.pythonServerUrl;
    var serviceName = payload.serviceName || '';

    if (!targetUrl) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false,
        message: 'serviceUrl 필드가 누락되었습니다.'
      })).setMimeType(ContentService.MimeType.JSON);
    }

    var normalizedUrl = String(targetUrl).trim().replace(/\/+$/, '');
    var props = PropertiesService.getScriptProperties();
    props.setProperty('PYTHON_SERVER_URL', normalizedUrl);
    props.setProperty('SERVICE_URL', normalizedUrl);
    props.setProperty('CLOUD_RUN_URL', normalizedUrl);
    if (serviceName) {
      props.setProperty('SERVICE_NAME', String(serviceName).trim());
    }

    return ContentService.createTextOutput(JSON.stringify({
      success: true,
      serviceName: serviceName || null,
      serviceUrl: normalizedUrl,
      message: 'PYTHON_SERVER_URL 동기화 완료: ' + normalizedUrl
    })).setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({
      success: false,
      error: err && err.message ? err.message : String(err)
    })).setMimeType(ContentService.MimeType.JSON);
  }
}

/**
 * 현재 유효한 FastAPI 서버 기본 URL을 조회하는 내부 헬퍼 함수
 *
 * @return {string} 끝 슬래시가 제거된 서버 URL (미설정 시 빈 문자열)
 */
function getPythonServerUrl_() {
  var props = PropertiesService.getScriptProperties();
  var propUrl = props.getProperty('PYTHON_SERVER_URL')
    || props.getProperty('CLOUD_RUN_URL')
    || props.getProperty('SERVICE_URL');

  if (propUrl && String(propUrl).trim() !== '') {
    return String(propUrl).trim().replace(/\/+$/, '');
  }
  return (typeof CLOUD_RUN_URL === 'string' && CLOUD_RUN_URL.trim() !== '')
    ? CLOUD_RUN_URL.trim().replace(/\/+$/, '')
    : '';
}

/**
 * UI의 서버 설정 모달에서 사용자가 입력한 FastAPI 서버 URL을 ScriptProperties에 저장합니다.
 *
 * @param {string} url - FastAPI 서버 기본 URL (http:// 또는 https://)
 * @return {object} 저장 결과 상태 객체
 */
function savePythonServerUrl(url) {
  var cleaned = url ? String(url).trim().replace(/\/+$/, '') : '';
  var props = PropertiesService.getScriptProperties();

  if (!cleaned) {
    props.deleteProperty('PYTHON_SERVER_URL');
    props.deleteProperty('CLOUD_RUN_URL');
    props.deleteProperty('SERVICE_URL');
    var fallback = getPythonServerUrl_();
    return {
      success: true,
      configured: Boolean(fallback),
      serverUrl: fallback,
      message: '스크립트 속성 서버 URL이 초기화되었습니다.'
    };
  }

  if (!/^https?:\/\/.+/.test(cleaned)) {
    var currentUrl = getPythonServerUrl_();
    return {
      success: false,
      configured: Boolean(currentUrl),
      serverUrl: currentUrl,
      message: '올바른 http:// 또는 https:// URL 형식을 입력해 주세요.'
    };
  }

  props.setProperty('PYTHON_SERVER_URL', cleaned);
  props.setProperty('SERVICE_URL', cleaned);
  props.setProperty('CLOUD_RUN_URL', cleaned);

  return {
    success: true,
    configured: true,
    serverUrl: cleaned,
    message: 'FastAPI 서버 URL이 저장되었습니다.'
  };
}

/**
 * 현재 스크립트 속성의 서버 URL 설정 여부를 조회합니다.
 *
 * @return {object} { configured, serverUrl }
 */
function getServerConfigStatus() {
  var url = getPythonServerUrl_();
  return {
    configured: Boolean(url),
    serverUrl: url
  };
}

/**
 * FastAPI 서버의 /health 엔드포인트를 UrlFetchApp으로 호출해 연결 상태 및 지연 시간을 점검합니다.
 *
 * @return {object} 연결 성공 여부, 지연 시간(ms), 서버 메타정보
 */
function connectPythonServer() {
  var baseUrl = getPythonServerUrl_();
  var startedAt = Date.now();

  if (!baseUrl) {
    return {
      connected: false,
      status: 'unconfigured',
      serverUrl: '',
      message: 'FastAPI 서버 URL이 설정되지 않았습니다. 상단 서버 상태 배지를 눌러 Cloud Run URL을 등록해 주세요.',
      latencyMs: 0
    };
  }

  try {
    var res = UrlFetchApp.fetch(baseUrl + '/health', {
      method: 'get',
      muteHttpExceptions: true,
      followRedirects: true,
      headers: { 'Accept': 'application/json' }
    });
    var code = res.getResponseCode();
    var latencyMs = Date.now() - startedAt;
    var ok = code >= 200 && code < 300;
    var body = null;

    try {
      body = JSON.parse(res.getContentText() || '{}');
    } catch (parseErr) {
      body = null;
    }

    return {
      connected: ok,
      status: ok ? 'connected' : 'error',
      httpStatus: code,
      serverUrl: baseUrl,
      message: ok ? 'FastAPI 서버 연결됨' : ('서버 응답 오류 (HTTP ' + code + ')'),
      latencyMs: latencyMs,
      serverInfo: body
    };
  } catch (err) {
    return {
      connected: false,
      status: 'unreachable',
      serverUrl: baseUrl,
      message: err && err.message ? err.message : 'FastAPI 서버 연결에 실패했습니다.',
      latencyMs: Date.now() - startedAt
    };
  }
}

/**
 * 사용자가 '예시 도로망 불러오기' 버튼을 클릭했을 때
 * FastAPI 서버의 /astar/presets 엔드포인트를 UrlFetchApp으로 호출해 프리셋 데이터를 가져옵니다.
 *
 * @return {object} { success, presets, message }
 */
function fetchAStarPresets() {
  var baseUrl = getPythonServerUrl_();
  if (!baseUrl) {
    return {
      success: false,
      message: 'FastAPI 서버 URL이 설정되지 않았습니다.',
      presets: []
    };
  }

  try {
    var res = UrlFetchApp.fetch(baseUrl + '/astar/presets', {
      method: 'get',
      muteHttpExceptions: true,
      followRedirects: true,
      headers: { 'Accept': 'application/json' }
    });
    var code = res.getResponseCode();
    var text = res.getContentText() || '[]';
    if (code < 200 || code >= 300) {
      return {
        success: false,
        message: '프리셋 조회 실패 (HTTP ' + code + ')',
        presets: []
      };
    }
    return {
      success: true,
      presets: JSON.parse(text)
    };
  } catch (err) {
    return {
      success: false,
      message: err && err.message ? err.message : '프리셋 조회 중 네트워크 오류가 발생했습니다.',
      presets: []
    };
  }
}

/**
 * FastAPI / Pydantic 오류 응답(문자열 또는 detail 배열)을 사람이 읽기 쉬운 메시지로 변환합니다.
 *
 * @param {*} data - 파싱된 JSON 오류 응답
 * @param {number} httpCode - HTTP 상태 코드
 * @return {string} 정제된 오류 메시지
 */
function formatFastApiError_(data, httpCode) {
  if (data && data.detail) {
    if (typeof data.detail === 'string') {
      return data.detail;
    }
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      return data.detail.map(function (item) {
        var loc = Array.isArray(item.loc) ? item.loc.slice(1).join('.') : '';
        var msg = item.msg || '입력값 검증 오류';
        return loc ? ('[' + loc + '] ' + msg) : msg;
      }).join(' / ');
    }
  }
  return 'A* 알고리즘 서버 요청 실패 (HTTP ' + httpCode + ')';
}

/**
 * 사용자가 출발 거점·도착 거점·도로망·휴리스틱 설정을 입력하고 [탐색 시작]을 눌렀을 때만
 * FastAPI 서버(/astar/simulate)를 UrlFetchApp으로 호출해 단계별 A* 탐색 스냅샷을 반환합니다.
 *
 * @param {object} payload - { nodes, edges, start_node, goal_node, heuristic }
 * @return {object} FastAPI AStarSimulationResponse JSON 또는 오류 객체
 */
function runAStarSimulation(payload) {
  var baseUrl = getPythonServerUrl_();
  if (!baseUrl) {
    return {
      success: false,
      message: 'FastAPI 서버 URL이 설정되지 않았습니다. 상단 서버 상태 배지에서 Cloud Run URL을 먼저 등록해 주세요.'
    };
  }

  try {
    var res = UrlFetchApp.fetch(baseUrl + '/astar/simulate', {
      method: 'post',
      contentType: 'application/json',
      payload: JSON.stringify(payload || {}),
      muteHttpExceptions: true,
      followRedirects: true,
      headers: { 'Accept': 'application/json' }
    });
    var code = res.getResponseCode();
    var text = res.getContentText() || '{}';
    var data = {};

    try {
      data = JSON.parse(text);
    } catch (parseErr) {
      return {
        success: false,
        httpStatus: code,
        message: '서버 응답 JSON 파싱 실패 (HTTP ' + code + ')'
      };
    }

    if (code < 200 || code >= 300) {
      return {
        success: false,
        httpStatus: code,
        message: formatFastApiError_(data, code)
      };
    }

    return data;
  } catch (err) {
    return {
      success: false,
      message: err && err.message ? err.message : 'FastAPI 서버 통신 중 네트워크 오류가 발생했습니다.'
    };
  }
}

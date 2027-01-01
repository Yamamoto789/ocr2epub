//! Settings of the optional vision model check.
//!
//! The engine sends page images to this destination, so the desktop process validates it before
//! any worker starts, independently of the interface. Messages never repeat the address or key.
use serde::{Deserialize, Serialize};
use tauri::Url;

const NOVITA: &str = "https://api.novita.ai/openai/chat/completions";

/// The engine inherits this variable. The interface only learns whether it is set.
pub fn has_novita_key() -> bool {
    std::env::var("NOVITA_API_KEY").is_ok_and(|key| !key.trim().is_empty())
}

#[derive(Clone, Copy, Default, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Provider {
    #[default]
    Off,
    Ollama,
    Vllm,
    Novita,
    Compatible,
}

#[derive(Default, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Scope {
    #[default]
    Smart,
    All,
}

// No Debug on purpose: the key must not end up in logs.
#[derive(Deserialize, Serialize)]
#[serde(default, deny_unknown_fields, rename_all = "camelCase")]
pub struct Visual {
    provider: Provider,
    endpoint: String,
    model: String,
    scope: Scope,
    crop: bool,
    limit: u16,
    workers: u8,
    consent: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    api_key: Option<String>,
}

impl Default for Visual {
    fn default() -> Self {
        Self {
            provider: Provider::Off,
            endpoint: String::new(),
            model: String::new(),
            scope: Scope::Smart,
            crop: true,
            limit: 20,
            workers: 1,
            consent: false,
            api_key: None,
        }
    }
}

fn is_local(url: &Url) -> bool {
    matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]"))
}

impl Visual {
    pub fn is_off(&self) -> bool {
        self.provider == Provider::Off
    }

    /// Accept a complete configuration for one conversion, or explain what is missing.
    pub fn check(mut self, proof: bool) -> Result<Self, String> {
        if self.is_off() {
            return Ok(Self::default());
        }
        if !proof {
            return Err("視覺複查需要開啟多輪校對報告".into());
        }
        if !(1..=5000).contains(&self.limit) || !(1..=4).contains(&self.workers) {
            return Err("視覺複查的上限或同時請求數無效".into());
        }
        self.model = self.model.trim().to_owned();
        if self.model.is_empty()
            || self.model.len() > 200
            || self.model.chars().any(char::is_control)
        {
            return Err("視覺模型名稱無效".into());
        }

        let url = Url::parse(self.endpoint.trim()).map_err(|_| "視覺服務位址無效")?;
        if !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
            || !url.path().ends_with("/chat/completions")
        {
            return Err("視覺服務位址須以 /chat/completions 結尾，且不含帳號或參數".into());
        }
        let local = is_local(&url);
        let allowed = match self.provider {
            Provider::Ollama | Provider::Vllm => local && matches!(url.scheme(), "http" | "https"),
            Provider::Compatible => url.scheme() == "https" || (local && url.scheme() == "http"),
            Provider::Novita => url.as_str() == NOVITA,
            Provider::Off => false,
        };
        if !allowed {
            return Err("不允許這個視覺服務位址。外部服務須使用 HTTPS".into());
        }
        // A local Ollama forwards these models to its own cloud, which would bypass the consent.
        if self.provider == Provider::Ollama
            && (self.model.ends_with("-cloud") || self.model.ends_with(":cloud"))
        {
            return Err("Ollama 的雲端模型會把影像傳到網路，請改用本機模型".into());
        }
        // A compatible service on this computer may still forward images, so it needs consent too.
        let external = matches!(self.provider, Provider::Novita | Provider::Compatible);
        if external && !self.consent {
            return Err("尚未同意將頁面影像傳送至視覺服務".into());
        }

        self.api_key = self
            .api_key
            .map(|key| key.trim().to_owned())
            .filter(|key| !key.is_empty());
        if let Some(key) = &self.api_key {
            if !external || local {
                return Err("本機視覺服務不使用 API 金鑰".into());
            }
            if key.len() > 4096 || !key.chars().all(|c| c.is_ascii_graphic()) {
                return Err("API 金鑰格式無效".into());
            }
        } else if self.provider == Provider::Novita && !has_novita_key() {
            return Err("請輸入 Novita API 金鑰".into());
        }
        self.endpoint = url.into();
        Ok(self)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    const LOCAL: &str = "http://127.0.0.1:8000/v1/chat/completions";

    fn check(change: Value) -> Result<Value, String> {
        let mut value = json!({"provider":"compatible","endpoint":"https://ocr.example/v1/chat/completions",
            "model":"ocr","scope":"smart","crop":true,"limit":20,"workers":1,"consent":true});
        for (key, item) in change.as_object().unwrap() {
            value[key] = item.clone();
        }
        let visual: Visual = serde_json::from_value(value).map_err(|e| e.to_string())?;
        visual.check(true).map(|v| serde_json::to_value(v).unwrap())
    }

    #[test]
    fn is_off_by_default_and_requires_proof() {
        let off: Visual = serde_json::from_value(json!({})).unwrap();
        assert!(off.is_off() && off.check(false).is_ok());
        // Leftover settings of a disabled check are dropped, including the key.
        let off = check(json!({"provider":"off","apiKey":"secret"})).unwrap();
        assert!(off.get("apiKey").is_none() && off["endpoint"] == "");
        let local = json!({"provider":"ollama","model":"ocr",
            "endpoint":"http://127.0.0.1:11434/v1/chat/completions"});
        let local = |proof| {
            serde_json::from_value::<Visual>(local.clone())
                .unwrap()
                .check(proof)
                .is_ok()
        };
        assert!(local(true) && !local(false));
    }

    #[test]
    fn destinations_are_restricted() {
        let to = |provider: &str, endpoint: &str| {
            let mut change = json!({"provider":provider,"endpoint":endpoint});
            if provider == "novita" {
                change["apiKey"] = json!("secret");
            }
            check(change).is_ok()
        };
        for local in [
            "http://127.0.0.1:8000/v1/chat/completions",
            "http://localhost:8000/v1/chat/completions",
            "http://[::1]:8000/v1/chat/completions",
        ] {
            assert!(to("ollama", local) && to("vllm", local) && to("compatible", local));
            assert!(!to("novita", local));
        }
        let external = "https://ocr.example/v1/chat/completions";
        assert!(to("compatible", external) && to("novita", NOVITA));
        for provider in ["ollama", "vllm", "novita"] {
            assert!(!to(provider, external));
        }
        for bad in [
            "http://ocr.example/v1/chat/completions",
            "http://127.0.0.1.example/v1/chat/completions",
            "http://localhost.example/v1/chat/completions",
            "http://127.0.0.1@ocr.example/v1/chat/completions",
            "https://user:pass@ocr.example/v1/chat/completions",
            "https://ocr.example/v1/chat/completions?key=secret",
            "https://ocr.example/v1/chat/completions#top",
            "https://ocr.example/v1",
            "http://192.168.1.2:8000/v1/chat/completions",
            "http://0.0.0.0:8000/v1/chat/completions",
            "file:///tmp/chat/completions",
            "127.0.0.1:8000/v1/chat/completions",
            "",
        ] {
            for provider in ["ollama", "vllm", "compatible", "novita"] {
                assert!(!to(provider, bad), "{provider} {bad}");
            }
        }
    }

    #[test]
    fn external_services_need_consent() {
        for change in [
            json!({"consent":false}),
            json!({"consent":false,"provider":"novita","endpoint":NOVITA}),
            json!({"consent":false,"endpoint":LOCAL}),
        ] {
            assert!(check(change).unwrap_err().contains("同意"));
        }
        assert!(check(json!({"consent":false,"provider":"vllm","endpoint":LOCAL})).is_ok());
        for model in ["gpt-oss:120b-cloud", "ocr:cloud"] {
            let change = json!({"provider":"ollama","endpoint":LOCAL,"model":model});
            assert!(check(change).unwrap_err().contains("雲端模型"));
        }
    }

    #[test]
    fn keys_only_go_to_external_services() {
        assert_eq!(
            check(json!({"apiKey":" secret "})).unwrap()["apiKey"],
            "secret"
        );
        assert!(check(json!({"apiKey":" "}))
            .unwrap()
            .get("apiKey")
            .is_none());
        assert!(!check(json!({"apiKey":"a\nsecret"}))
            .unwrap_err()
            .contains("secret"));
        for provider in ["ollama", "vllm", "compatible"] {
            let change = json!({"provider":provider,"endpoint":LOCAL,"apiKey":"secret"});
            assert!(check(change).unwrap_err().contains("金鑰"));
        }
    }

    #[test]
    fn limits_are_bounded() {
        for (key, good, bad) in [("limit", [1, 5000], [0, 5001]), ("workers", [1, 4], [0, 5])] {
            assert!(good.iter().all(|n| check(json!({key:n})).is_ok()));
            assert!(bad.iter().all(|n| check(json!({key:n})).is_err()));
        }
        assert!(check(json!({"model":" "})).is_err());
        assert!(check(json!({"scope":"some"})).is_err());
        assert!(check(json!({"folder":"/tmp"})).is_err());
    }
}

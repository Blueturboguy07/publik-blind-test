#[tokio::main]
async fn main() {
    let client = reqwest::Client::builder().connect_timeout(std::time::Duration::from_secs(15)).build().unwrap();
    match client.get("https://publikhq.com/api/iris/anisette-servers").send().await {
        Ok(answer) => println!("RESULT ok status={}", answer.status()),
        Err(error) => println!("RESULT failed connect={} timeout={} error={:?}", error.is_connect(), error.is_timeout(), error),
    }
}

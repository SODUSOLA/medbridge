from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://medbridge:medbridge@localhost:5433/medbridge"
    test_database_url: str = "postgresql+psycopg://medbridge:medbridge@localhost:5433/medbridge_test"
    llm_provider: str = "gemini"
    llm_model: str = ""
    llm_api_key: str = ""
    illness_forecast_enabled: bool = True
    api_base_url: str = "http://localhost:8000"


settings = Settings()

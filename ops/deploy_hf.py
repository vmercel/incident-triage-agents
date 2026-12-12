"""Mirror the repo to a Hugging Face Space (Streamlit SDK). Needs HF_TOKEN and HF_SPACE (user/space)."""
import os

from huggingface_hub import HfApi

api = HfApi(token=os.environ["HF_TOKEN"])
space = os.environ["HF_SPACE"]
api.create_repo(space, repo_type="space", space_sdk="streamlit", exist_ok=True)
api.upload_folder(folder_path=".", repo_id=space, repo_type="space",
                  ignore_patterns=[".git/*", ".github/*", "*.db", "__pycache__/*", "evals/report.json", ".venv/*"],
                  commit_message=f"Deploy {os.getenv('GITHUB_SHA', 'manual')[:7]}")
print("deployed", space)

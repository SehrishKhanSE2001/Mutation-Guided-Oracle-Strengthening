import time
import re

import yaml
from litellm import completion, litellm

from mutahunter.core.prompt_factory import YAMLFixerPromptFactory


class LLMRouter:
    # def __init__(self, model: str, api_base: str = "") -> None:
    def __init__(
        self,
        model: str,
        api_base: str = "",
        yaml_fixer_template: str = "utils/yaml_fixer_user.txt",
    ) -> None:
        """
        Initialize the LLMRouter with a model and optional API base URL.
        """
        self.model = model
        self.api_base = api_base
        self.total_cost = 0
        litellm.success_callback = [self.track_cost_callback]
        # self.yaml_prompt = YAMLFixerPromptFactory().get_prompt()
        self.yaml_prompt = YAMLFixerPromptFactory().get_prompt(yaml_fixer_template)

    def track_cost_callback(
        self,
        kwargs,  # kwargs to completion
        completion_response,  # response from completion
        start_time,
        end_time,  # start/end time
    ):
        try:
            response_cost = kwargs.get("response_cost", 0)
            self.total_cost += response_cost
        except:
            pass

    def generate_response(
        self, prompt: dict, max_tokens: int = 4096, streaming: bool = False
    ) -> tuple:
        """
        Call the LLM model with the provided prompt and return the generated response.

        Args:
            prompt (dict): A dictionary containing 'system' and 'user' keys.
            max_tokens (int): Maximum number of tokens for the response.
            streaming (bool): Flag to enable or disable streaming response.

        Returns:
            tuple: Generated response, prompt tokens used, and completion tokens used.
        """
        self._validate_prompt(prompt)
        messages = self._build_messages(prompt)
        completion_params = self._build_completion_params(
            messages, max_tokens, streaming
        )

        try:
            if streaming:
                response_chunks = self._stream_response(completion_params)
                return self._process_response(response_chunks, messages)
            else:
                return self._non_stream_response(completion_params)
        except Exception as e:
            print(f"Error during response generation: {e}")
            return "", 0, 0

    def _validate_prompt(self, prompt: dict) -> None:
        """
        Validate that the prompt contains the required keys.
        """
        if "system" not in prompt or "user" not in prompt:
            raise Exception(
                "The prompt dictionary must contain 'system' and 'user' keys."
            )

    def _build_messages(self, prompt: dict) -> list:
        """
        Build the messages list from the prompt.
        """
        return [
            {"role": "system", "content": prompt["system"]},
            {"role": "user", "content": prompt["user"]},
        ]

    def _build_completion_params(
        self, messages: list, max_tokens: int, streaming: bool
    ) -> dict:
        """
        Build the parameters for the LLM completion call.
        """
        completion_params = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "stream": streaming,
            "temperature": 0.0,
        }
        if (
            "ollama" in self.model
            or "huggingface" in self.model
            or self.model.startswith("openai/")
        ):
            completion_params["api_base"] = self.api_base
        return completion_params

    def _stream_response(self, completion_params: dict) -> list:
        """
        Stream the response from the LLM model.
        """
        response_chunks = []
        # print("\nStreaming results from LLM model...")
        # print("\n========== ACTUAL LLM REQUEST ==========")
        # print("MODEL:", completion_params["model"])

        # for message in completion_params["messages"]:
            # print(f"\n========== {message['role'].upper()} PROMPT ==========")
            # print(message["content"])

        # print("\n========== END ACTUAL LLM REQUEST ==========\n")
        response = completion(**completion_params)

        for chunk in response:
            # print(chunk.choices[0].delta.content or "", end="", flush=True)
            response_chunks.append(chunk)
            time.sleep(0.01)

        if response_chunks:
            last_chunk = response_chunks[-1]
            # print("\nFinish reason:", last_chunk.choices[0].finish_reason)
            # print("Usage:", getattr(last_chunk, "usage", None))

        # print("\n")
        return response_chunks

    def _non_stream_response(self, completion_params: dict) -> tuple:
        """
        Get the non-streamed response from the LLM model.
        """
        response = completion(**completion_params)
        content = response["choices"][0]["message"]["content"]
        prompt_tokens = int(response["usage"]["prompt_tokens"])
        completion_tokens = int(response["usage"]["completion_tokens"])
        return content, prompt_tokens, completion_tokens

    def _process_response(self, response_chunks: list, messages: list) -> tuple:
        """
        Process the streamed response chunks into a final response.
        """
        model_response = litellm.stream_chunk_builder(
            response_chunks, messages=messages
        )
        content = model_response["choices"][0]["message"]["content"]
        prompt_tokens = int(model_response["usage"]["prompt_tokens"])
        completion_tokens = int(model_response["usage"]["completion_tokens"])
        print(f"content: {content}")
        return content, prompt_tokens, completion_tokens

    # def extract_yaml_from_response(self, response: str) -> dict:
    #     # remove string between <think> and </think>, including tages
    #     #response = re.sub(r'<think>.*?</think>', '', response, flags=re.DOTALL)
    #     #response = response.strip().removeprefix("```yaml").removesuffix("```")
    #     match = re.findall(r'```(?:yml|yaml)(.*?)```', response, flags=re.DOTALL)
    #     response = match[0] if match else response
    #     print(f"response: {response}")
    #     response = '\n'.join(line for line in response.splitlines() if '```' not in line)
    #     return yaml.safe_load(response)
    #     #max_retries = 3
    #     #for attempt in range(max_retries):
    #     #    try:
    #     #        return yaml.safe_load(response)
    #     #    except Exception as e:
    #     #        if attempt < max_retries - 1:
    #     #            print("attempting to fix yaml")
    #     #            print(str(e))
    #     #            response = self._attempt_yaml_fix(str(e), response)
    #     #            response = '\n'.join(line for line in response.splitlines() if '```' not in line)
    #     #            print(response)
    #     #        else:
    #     #            return []

    def extract_yaml_from_response(self, response: str) -> dict:
        # Remove content inside <think> tags
        response = re.sub(
            r'<think>.*?</think>',
            '',
            response,
            flags=re.DOTALL
        )

        max_retries = 3

        for attempt in range(max_retries):
            try:
                # Extract YAML from code fences if present
                match = re.findall(
                    r'```(?:yml|yaml)(.*?)```',
                    response,
                    flags=re.DOTALL
                )

                cleaned_response = match[0] if match else response

                cleaned_response = '\n'.join(
                    line for line in cleaned_response.splitlines()
                    if '```' not in line
                )

                parsed_response = yaml.safe_load(cleaned_response)

                if parsed_response is None:
                    raise ValueError("Empty YAML response")

                return parsed_response

            except Exception as e:
                if attempt < max_retries - 1:
                    print(f"YAML parsing failed. Attempt {attempt + 1}/{max_retries}")
                    print(f"Error: {e}")
                    print("Attempting to fix YAML...")

                    response = self._attempt_yaml_fix(
                        str(e),
                        response
                    )

                    if not response:
                        print("YAML fixer returned an empty response.")
                        return {}

                else:
                    print("YAML parsing failed after all retry attempts.")
                    print(f"Final error: {e}")
                    return {}

        return {}


    def _attempt_yaml_fix(self, error, content):
        user_prompt = self.yaml_prompt.yaml_fixer_user_prompt.render(
            {
                "content": content,
                "error": error,
            }
        )
        fix_response, _, _ = self.generate_response(
            prompt={"system": "", "user": user_prompt}, streaming=False
        )
        return fix_response

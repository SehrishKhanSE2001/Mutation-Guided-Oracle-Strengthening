"""
Module for generating prompts based on the programming language.
"""

from importlib import resources

from jinja2 import Environment, FileSystemLoader


class TestGenerationPromptFactory:
    @staticmethod
    def get_prompt():
        return TestGenerationPrompt()


class TestGenerationPrompt:
    def __init__(self):
        env = Environment(
            loader=FileSystemLoader(
                resources.files(__package__).joinpath(
                    "templates",
                )
            )
        )
        self.analyzer_system_prompt = env.get_template(
            "test_generation/analyzer_system.txt"
        )
        self.analyzer_user_prompt = env.get_template(
            "test_generation/analyzer_user.txt"
        )
        self.test_generator_system_prompt = env.get_template(
            "test_generation/test_generator_system.txt"
        )
        self.test_generator_user_prompt = env.get_template(
            "test_generation/test_generator_user.txt"
        )
        self.fix_assert_system_prompt = env.get_template(
            "test_generation/fix_assert_system.txt"
        )
        self.fix_assert_user_prompt = env.get_template(
            "test_generation/fix_assert_user.txt"
        )
        self.fix_comp_system_prompt = env.get_template(
            "test_generation/fix_comp_system.txt"
        )
        self.fix_comp_user_prompt = env.get_template(
            "test_generation/fix_comp_user.txt"
        )


class TestGenerationWithMutationPromptFactory:
    @staticmethod
    def get_prompt():
        return TestGenerationWithMutationPrompt()


class TestGenerationWithMutationPrompt:
    def __init__(self):
        env = Environment(
            loader=FileSystemLoader(
                resources.files(__package__).joinpath(
                    "templates",
                )
            )
        )
        self.analyzer_system_prompt = env.get_template(
            "test_generation/analyzer_system.txt"
        )
        self.analyzer_user_prompt = env.get_template(
            "test_generation/analyzer_user.txt"
        )
        self.test_generator_system_prompt = env.get_template(
            "test_generation/test_generator_with_mutants_system.txt"
        )
        self.test_generator_user_prompt = env.get_template(
            "test_generation/test_generator_with_mutants_user.txt"
        )


class MutationTestingPromptFactory:
    """Factory class to generate prompts based on the programming language."""

    @staticmethod
    def get_prompt():
        return MutationTestingPrompt()


class MutationTestingPrompt:
    """Base prompt class with system and user prompts."""

    def __init__(self):
        env = Environment(
            loader=FileSystemLoader(
                resources.files(__package__).joinpath(
                    "templates",
                )
            )
        )
        self.analyzer_system_prompt = env.get_template(
            "mutant_generation/analyzer_system.txt"
        )
        self.analyzer_user_prompt = env.get_template(
            "mutant_generation/analyzer_user.txt"
        )
        self.mutator_system_prompt = env.get_template(
            "mutant_generation/mutator_system.txt"
        )
        self.mutator_user_prompt = env.get_template(
            "mutant_generation/mutator_user.txt"
        )


class YAMLFixerPromptFactory:
    @staticmethod
    def get_prompt(template_name="utils/yaml_fixer_user.txt"):
        return YAMLFixerPrompt(template_name)


class YAMLFixerPrompt:
    def __init__(self, template_name="utils/yaml_fixer_user.txt"):
        env = Environment(
            loader=FileSystemLoader(
                resources.files(__package__).joinpath(
                    "templates",
                )
            )
        )
        self.yaml_fixer_user_prompt = env.get_template(template_name)

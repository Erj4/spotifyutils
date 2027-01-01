from setuptools import find_packages, setup

setup(
    name="spotifyutils",
    version="0.3",
    py_modules="spotifyutils",
    packages=find_packages("src"),
    package_dir={"": "src"},
    install_requires=[
        "Click",
        "pyyaml",
        "spotipy>=2.26",
    ],
    extras_require={"discord": ["discord"]},
    entry_points={
        "console_scripts": ["spotifyutils=spotifyutils:cli"]
    }
)

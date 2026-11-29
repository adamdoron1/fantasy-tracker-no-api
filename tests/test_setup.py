from ftna import config, store


def test_data_dir_is_isolated(data_dir):
    assert config.DATA_DIR == data_dir
    assert store.LEAGUES_DIR.parent == data_dir
    assert "fantasy-tracker-no-api/data" not in str(config.DB_PATH)

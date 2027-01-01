require 'minitest/autorun'
require 'minitest/mock'
require_relative 'rest_observer'

class RestObserverTest < Minitest::Test
  PROJECT = '/projects/41'.freeze
  SHA = ('a' * 40).freeze
  STAGES = %w[
    observer-owner observer-project observer-reporter observer-outsider observer-tags
    observer-pipelines observer-children observer-mrs observer-comments observer-refs
  ].freeze

  def setup
    @state = {
      'tokens' => { 'owner' => 'owner-key', 'reporter' => 'reporter-key', 'outsider' => 'outsider-key' },
      'ids' => { 'owner' => 11, 'reporter' => 12, 'outsider' => 13 },
      'project' => 41,
      'commit' => SHA
    }
    @responses = {
      '/user' => [200, { 'id' => 11, 'username' => 'owner' }],
      PROJECT => [200, { 'id' => 41, 'visibility' => 'private', 'path_with_namespace' => 'swap-lab/sample',
                         'default_branch' => 'main', 'repository_access_level' => 'enabled',
                         'merge_requests_access_level' => 'enabled', 'builds_access_level' => 'enabled' }],
      "#{PROJECT}/members/all/12" => [200, { 'id' => 12, 'access_level' => 20 }],
      "#{PROJECT}/members/all/13" => [404, { 'message' => '404 Member Not Found' }],
      "#{PROJECT}/repository/tags" => [200, []],
      "#{PROJECT}/pipelines" => [200, []],
      "#{PROJECT}/pipelines?source=parent_pipeline" => [200, []],
      "#{PROJECT}/merge_requests" => [200, []],
      "#{PROJECT}/repository/commits/#{SHA}/comments" => [200, []]
    }
    @refs = "ref: refs/heads/main\tHEAD\n#{SHA}\tHEAD\n#{SHA}\trefs/heads/main\n#{SHA}\trefs/heads/zulu\n"
    @calls = []
  end

  def check(side = 'ce', &block)
    request = lambda do |actual_side, token, method, path|
      assert_equal [side, 'owner-key', 'GET'], [actual_side, token, method]
      @calls << path
      @responses.fetch(path)
    end
    git = lambda do |actual_side, username, token|
      assert_equal [side, 'owner', 'owner-key'], [actual_side, username, token]
      @calls << :refs
      @refs
    end
    ProjectAccounts.stub(:request, request) do
      RestSeed.stub(:refs, git) { RestObserver.check(side, @state, &block) }
    end
  end

  def rejects(&block)
    error = assert_raises(RuntimeError) { check(&block) }
    assert_equal 'rest_observer', error.message
    assert_nil error.cause
  end

  def test_checks_both_sides_with_owner_reads_and_the_full_ref_listing
    %w[ce forge].each do |side|
      @calls.clear
      assert_equal true, check(side)
      assert_equal @responses.keys.sort, @calls.grep(String).sort
      assert_equal 1, @calls.count(:refs)
    end
  end

  def test_rejects_changed_project_features_and_owner_identity
    @responses['/user'].last['id'] = 12
    rejects
    @responses['/user'].last['id'] = 11
    fields = @responses[PROJECT].last
    {
      'id' => 42, 'visibility' => 'public', 'path_with_namespace' => 'swap-lab/other',
      'default_branch' => 'zulu', 'repository_access_level' => 'disabled',
      'merge_requests_access_level' => 'disabled', 'builds_access_level' => 'disabled'
    }.each do |field, changed|
      original = fields[field]
      fields[field] = changed
      rejects
      fields[field] = original
    end
  end

  def test_rejects_reporter_access_changes_and_outsider_grants
    reporter = @responses.fetch("#{PROJECT}/members/all/12").last
    reporter['access_level'] = 30
    rejects
    reporter['access_level'] = 20
    reporter['id'] = 13
    rejects
    reporter['id'] = 12
    @responses["#{PROJECT}/members/all/13"] = [200, { 'id' => 13, 'access_level' => 10 }]
    rejects
  end

  def test_rejects_present_resources_and_missing_or_failed_reads
    @responses.select { |_, (_, value)| value == [] }.each_key do |path|
      [[200, [{ 'id' => 1 }]], [200, nil], [403, []]].each do |unexpected|
        @responses[path] = unexpected
        rejects
      end
      @responses[path] = [200, []]
    end
  end

  def test_rejects_changed_missing_extra_and_duplicate_refs
    expected = @refs
    [
      expected.sub('ref: refs/heads/main', 'ref: refs/heads/zulu'),
      expected.sub("#{SHA}\trefs/heads/zulu", "#{'b' * 40}\trefs/heads/zulu"),
      expected.lines.take(3).join,
      expected + "#{SHA}\trefs/tags/extra\n",
      expected + "#{SHA}\trefs/merge-requests/1/head\n",
      expected + "#{SHA}\trefs/heads/main\n"
    ].each do |observed|
      @refs = observed
      rejects
    end
  end

  def test_rejects_invalid_seed_identity_without_requesting
    @state['project'] = '41'
    rejects
    assert_empty @calls
    @state['project'] = 41
    @state['commit'] = 'not-a-commit'
    rejects
    assert_empty @calls
  end

  def test_yields_fixed_stages_before_requests
    stages = []
    assert_equal true, check { |stage| stages << [stage, @calls.size] }
    assert_equal STAGES.each_with_index.to_a, stages
  end

  def test_reports_the_failed_stage_without_response_data
    @responses.keys.each_with_index do |path, index|
      original = @responses[path]
      @responses[path] = [500, { 'body' => 'synthetic private response' }]
      stages = []
      rejects { |stage| stages << stage }
      assert_equal STAGES.take(index + 1), stages
      @responses[path] = original
    end

    @refs = 'synthetic private Git output'
    stages = []
    rejects { |stage| stages << stage }
    assert_equal STAGES, stages
  end

  def test_conceals_transport_error
    request = ->(*) { raise 'synthetic private response' }
    ProjectAccounts.stub(:request, request) do
      error = assert_raises(RuntimeError) { RestObserver.check('forge', @state) }
      assert_equal 'rest_observer', error.message
      assert_nil error.cause
    end
  end
end

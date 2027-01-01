require 'minitest/autorun'

module Rails
  def self.env
    self
  end

  def self.production?
    true
  end
end

module Gitlab
  VERSION = '19.6.2'

  def self.ee?
    false
  end
end

class User
  def self.admins
    raise 'do-not-print-backend-errors'
  end
end

class LabFixtureTest < Minitest::Test
  def refusal(stage, marker: '1', interfaces: ['lo'], docker: true)
    original = ENV['GITCRAB_DISPOSABLE_LAB']
    ENV['GITCRAB_DISPOSABLE_LAB'] = marker
    stdout, stderr = capture_io do
      File.stub(:file?, ->(path) { path == '/.dockerenv' && docker }) do
        Dir.stub(:children, ->(path) { path == '/sys/class/net' ? interfaces : [] }) do
          error = assert_raises(SystemExit) { load File.expand_path('../gitaly/lab_fixture.rb', __dir__), true }
          refute error.success?
        end
      end
    end
    assert_empty stdout
    assert_equal "Adapter fixture failed at #{stage}\n", stderr
  ensure
    ENV['GITCRAB_DISPOSABLE_LAB'] = original
  end

  def test_requires_an_explicit_marker
    refusal('isolation', marker: nil)
    refusal('isolation', marker: 'do-not-print-this')
  end

  def test_requires_a_disposable_container_with_loopback_only
    refusal('isolation', docker: false)
    refusal('isolation', interfaces: [])
    refusal('isolation', interfaces: %w[lo eth0])
  end

  def test_requires_the_correct_rails_environment_and_edition
    Rails.stub(:production?, false) { refusal('edition') }
    Gitlab.stub(:ee?, true) { refusal('edition') }
  end

  def test_reports_only_the_stage_on_backend_failure
    refusal('accounts')
  end
end
